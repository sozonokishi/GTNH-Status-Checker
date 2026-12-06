local component = require("component")
local internet = require("internet")
local json = require("json")
local os = require("os")
local computer = require("computer")
 

--Setting up configurations
local BASE_URL = "https://gtnh-status-checker.onrender.com"
local API_ENDPOINT = BASE_URL .. "/update-crafts"
local INVENTORY_BEGIN = BASE_URL .. "/inventory/begin"
local INVENTORY_CHUNK = BASE_URL .. "/inventory/chunk"
local INVENTORY_COMMIT = BASE_URL .. "/inventory/commit"
--The key lives in its own file on this computer so it never ends up in the script (or in git).
local API_KEY_FILE = "/home/craft_api.key"

local INVENTORY_INTERVAL = 300 --seconds between inventory uploads (5 minutes)
local CHUNK_SIZE = 1000        --entries per /inventory/chunk request (server max is 1000; tested 2026-12-06: ~20% faster than 500)
local CHUNK_RETRIES = 2        --extra tries for a failed chunk
local SEND_BUDGET = 30         --no new inventory request starts later than this many seconds into a loop;
                               --the rest of the upload continues next loop, so craft posts stay 60 s apart
local DROP_LIMIT = 0.5         --an in-stock count below 50% of the last upload looks like a bad read
local MAX_SKIPS = 3            --after this many skipped uploads in a row, upload with force=true

local function readApiKey()
    local file, reason = io.open(API_KEY_FILE, "r")
    assert(file, "Cannot open " .. API_KEY_FILE .. ": " .. tostring(reason))
    local key = file:read("*a") or ""
    file:close()
    key = key:gsub("%s+", "") --drop spaces and line breaks picked up when pasting
    assert(#key > 0, API_KEY_FILE .. " is empty")
    return key
end

local HEADER =
    {
        ["Content-Type"] = "application/json",
        ["X-API-Key"] = readApiKey()
    }

--Sends the payload and reads the server's reply, so a rejected request is not reported as a success.
local function sendPayload(payload, url)
    local body = ""
    for chunk in internet.request(url or API_ENDPOINT, payload, HEADER, "POST") do
        body = body .. chunk
    end
    return body
end

--Setting up the function
local function getCpuCrafts()
    local cpus = component.me_interface.getCpus()
    local data = {}
    for _, cpu in ipairs(cpus) do
        --idle CPUs are skipped: each cpu method costs about 0.05 s and the server ignores idle entries
        if cpu.busy == true then
            --getting all the relevant data
            local activeItems = cpu.cpu.activeItems()
            local finalOutput = cpu.cpu.finalOutput()
            local isBusy = cpu.cpu.isBusy()
            local pendingItems = cpu.cpu.pendingItems()

            table.insert(data,
                {
                    ["activeItems"]=activeItems,
                    ["finalOutput"]=finalOutput,
                    ["isBusy"]=isBusy,
                    ["pendingItems"]=pendingItems,
                    ["cpu_name"]=cpu.name --not used by the server yet (phase 2: cancel by CPU name)
                }
            )
        end
    end

    return data
end


local function dataSerializer(data)
    --Checking if data is a table first
    assert(type(data) == "table", "data must be a table")

    --All CPUs idle: send an explicit empty list, since json libraries differ on how they encode an empty table
    if #data == 0 then
        return "[]"
    end

    local payload = json.encode(data)

    return payload
end


--Inventory upload (every 5 minutes, chunked)

--Base64 of a raw (binary) string. Item tags are gzip bytes, which JSON cannot carry.
local B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
local function base64(data)
    local out = {}
    for i = 1, #data, 3 do
        local a, b, c = data:byte(i, i + 2)
        local n = (a << 16) | ((b or 0) << 8) | (c or 0)
        local c1 = (n >> 18) & 63
        local c2 = (n >> 12) & 63
        local c3 = (n >> 6) & 63
        local c4 = n & 63
        out[#out + 1] = B64:sub(c1 + 1, c1 + 1) .. B64:sub(c2 + 1, c2 + 1)
            .. (b and B64:sub(c3 + 1, c3 + 1) or "=")
            .. (c and B64:sub(c4 + 1, c4 + 1) or "=")
    end
    return table.concat(out)
end

--Reads the network and keeps only entries in stock or craftable, slimmed down.
--Returns the list and how many of them are in stock.
local function readInventory()
    local raw = component.me_interface.getItemsInNetwork()
    local items = {}
    local inStock = 0
    for i = 1, #raw do
        local entry = raw[i]
        if entry.size > 0 or entry.isCraftable then
            local item =
                {
                    ["name"]=entry.name,
                    ["damage"]=entry.damage,
                    ["label"]=entry.label,
                    ["size"]=entry.size,
                    ["craftable"]=entry.isCraftable and true or false
                }
            --no tag means the key is left out (the server treats a missing tag as null)
            if entry.tag then
                item["tag"] = base64(entry.tag)
            end
            items[#items + 1] = item
            if entry.size > 0 then
                inStock = inStock + 1
            end
        end
        if i % 500 == 0 then
            os.sleep(0) --yield so the computer is not "too long without yielding"
        end
    end
    return items, inStock
end

--POSTs a table as JSON and returns the decoded reply. Anything but status "Success" is an error.
local function postJson(url, tbl)
    local reply = sendPayload(json.encode(tbl), url)
    local ok, decoded = pcall(json.decode, reply)
    if not ok or type(decoded) ~= "table" then
        error("unreadable reply: " .. tostring(reply):sub(1, 120))
    end
    if decoded.status ~= "Success" then
        error("server said: " .. tostring(decoded.message or decoded.status) ..
            (decoded.reason and (" (" .. tostring(decoded.reason) .. ")") or ""))
    end
    return decoded
end

local lastInStock = nil --in-stock count of the last successful upload (kept in memory only)
local skippedUploads = 0
local nextInventoryAt = 0 --uptime of the next upload; 0 means on the first loop
--The upload in progress, or nil. One upload takes about 14 chunks of ~4 s each (network time, measured
--2026-12-06), too long for one 60 s loop, so it is spread over several loops. The server keeps the
--snapshot open between requests, and the dashboard keeps showing the previous one until the commit.
local upload = nil

--Reads the inventory, runs the bad-read guard and opens a snapshot. Returns the new upload, or nil if skipped.
local function startUpload()
    local items, inStock = readInventory()
    if lastInStock and inStock < lastInStock * DROP_LIMIT then
        --looks like a bad read: wait and read once more
        print("Inventory: in-stock count dropped (" .. lastInStock .. " -> " .. inStock .. "), re-reading")
        os.sleep(10)
        items, inStock = readInventory()
        if inStock < lastInStock * DROP_LIMIT and skippedUploads < MAX_SKIPS then
            skippedUploads = skippedUploads + 1
            print("Inventory: still low (" .. inStock .. "), skipped upload " .. skippedUploads .. "/" .. MAX_SKIPS)
            return nil
        end
    end
    --after MAX_SKIPS skips in a row it is probably a real big withdrawal: let it through
    local force = skippedUploads >= MAX_SKIPS
    local snapshotId = postJson(INVENTORY_BEGIN, {}).snapshot_id
    return {items=items, inStock=inStock, force=force, snapshotId=snapshotId,
            seq=0, first=1, failures=0, loops=0, sendTime=0, maxChunk=0}
end

local function commitUpload(u)
    local ok, err = pcall(postJson, INVENTORY_COMMIT,
        {["snapshot_id"]=u.snapshotId, ["chunks"]=u.seq, ["items"]=#u.items, ["force"]=u.force and true or false})
    if not ok then
        --The server runs the same 50% check against its own last snapshot (status "Refused", reason "drop_guard").
        --After a restart this script has no last count, so a server refusal counts as a skip too;
        --otherwise a real big drop would be refused forever.
        local msg = tostring(err)
        if not u.force and msg:find("drop_guard", 1, true) then
            skippedUploads = skippedUploads + 1
            print("Inventory: server refused a big drop, skipped upload " .. skippedUploads .. "/" .. MAX_SKIPS)
            return
        end
        error(err, 0)
    end
    lastInStock = u.inStock
    skippedUploads = 0
    print(string.format("Inventory uploaded: %d items in %d chunks over %d loop(s), avg %.1fs / max %.1fs per chunk%s",
        #u.items, u.seq, u.loops, u.seq > 0 and u.sendTime / u.seq or 0, u.maxChunk, u.force and " (forced)" or ""))
end

--Called once per loop. Starts an upload when one is due, then sends chunks (and finally the commit)
--until SEND_BUDGET seconds of this loop have passed.
local function inventoryStep(loopStart)
    if upload == nil then
        if computer.uptime() < nextInventoryAt then return end
        nextInventoryAt = computer.uptime() + INVENTORY_INTERVAL
        upload = startUpload()
        if upload == nil then return end
    end
    local u = upload
    local total = math.ceil(#u.items / CHUNK_SIZE)
    u.loops = u.loops + 1
    while computer.uptime() - loopStart < SEND_BUDGET do
        if u.first > #u.items then
            upload = nil --cleared first, so a failed commit never leaves a half-finished upload behind
            commitUpload(u)
            return
        end
        local list = {}
        for i = u.first, math.min(u.first + CHUNK_SIZE - 1, #u.items) do
            list[#list + 1] = u.items[i]
        end
        local t0 = computer.uptime()
        local ok, err = pcall(postJson, INVENTORY_CHUNK, {["snapshot_id"]=u.snapshotId, ["seq"]=u.seq, ["items"]=list})
        local took = computer.uptime() - t0
        if ok then
            u.sendTime = u.sendTime + took
            u.maxChunk = math.max(u.maxChunk, took)
            u.seq = u.seq + 1
            u.first = u.first + CHUNK_SIZE
            u.failures = 0
            os.sleep(0)
        else
            u.failures = u.failures + 1
            if u.failures > CHUNK_RETRIES then
                upload = nil
                error("chunk " .. u.seq .. " failed: " .. tostring(err), 0)
            end
            if computer.uptime() - loopStart < SEND_BUDGET then
                os.sleep(1) --short pause before retrying; skipped when the retry waits for next loop anyway
            end
        end
    end
    print(string.format("Inventory: %d/%d chunks sent, continuing next loop", u.seq, total))
end


--Main script
while true do
    local loopStart = computer.uptime()
    local data = getCpuCrafts()
    print('got data')
    local payload = dataSerializer(data)
    print('got payload')

    local success, response = pcall(sendPayload, payload)

    if success == true and response:find('"Success"', 1, true) then
        print("Completed sending information")
    else
        --a wrong or missing key ends up here (HTTP 401)
        print("ERROR, something went wrong", response)
    end

    --Inventory runs after the craft post; nothing in it may stop this loop
    local ok, err = pcall(inventoryStep, loopStart)
    if not ok then
        upload = nil --give up on this upload; the next one starts at the next 5-minute mark
        print("Inventory ERROR: " .. tostring(err))
    end

    --Sleep only what is left of the 60 s, so inventory work doesn't push the next craft post
    --past the server's 70 s window (that would reset every craft's stuck count).
    os.sleep(math.max(1, 60 - (computer.uptime() - loopStart)))
end
