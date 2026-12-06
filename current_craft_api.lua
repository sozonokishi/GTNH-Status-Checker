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
local CHUNK_SIZE = 500         --entries per /inventory/chunk request
local CHUNK_RETRIES = 2        --extra tries for a failed chunk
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

local function uploadInventory(items, force)
    local snapshotId = postJson(INVENTORY_BEGIN, {}).snapshot_id
    local chunks = 0
    for first = 1, #items, CHUNK_SIZE do
        local list = {}
        for i = first, math.min(first + CHUNK_SIZE - 1, #items) do
            list[#list + 1] = items[i]
        end
        local body = {["snapshot_id"]=snapshotId, ["seq"]=chunks, ["items"]=list}
        local attempt = 0
        while true do
            local ok, err = pcall(postJson, INVENTORY_CHUNK, body)
            if ok then break end
            attempt = attempt + 1
            if attempt > CHUNK_RETRIES then
                error("chunk " .. chunks .. " failed: " .. tostring(err))
            end
            os.sleep(1)
        end
        chunks = chunks + 1
        os.sleep(0)
    end
    postJson(INVENTORY_COMMIT,
        {["snapshot_id"]=snapshotId, ["chunks"]=chunks, ["items"]=#items, ["force"]=force and true or false})
end

local lastInStock = nil --in-stock count of the last successful upload (kept in memory only)
local skippedUploads = 0

local function inventoryCycle()
    local items, inStock = readInventory()
    if lastInStock and inStock < lastInStock * DROP_LIMIT then
        --looks like a bad read: wait and read once more
        print("Inventory: in-stock count dropped (" .. lastInStock .. " -> " .. inStock .. "), re-reading")
        os.sleep(10)
        items, inStock = readInventory()
        if inStock < lastInStock * DROP_LIMIT and skippedUploads < MAX_SKIPS then
            skippedUploads = skippedUploads + 1
            print("Inventory: still low (" .. inStock .. "), skipped upload " .. skippedUploads .. "/" .. MAX_SKIPS)
            return
        end
    end
    --after MAX_SKIPS skips in a row it is probably a real big withdrawal: let it through
    local force = skippedUploads >= MAX_SKIPS
    local ok, err = pcall(uploadInventory, items, force)
    if not ok then
        --The server runs the same 50% check against its own last snapshot (status "Refused", reason "drop_guard").
        --After a restart this script has no last count, so a server refusal counts as a skip too;
        --otherwise a real big drop would be refused forever.
        local msg = tostring(err)
        if not force and msg:find("drop_guard", 1, true) then
            skippedUploads = skippedUploads + 1
            print("Inventory: server refused a big drop, skipped upload " .. skippedUploads .. "/" .. MAX_SKIPS)
            return
        end
        error(err, 0)
    end
    lastInStock = inStock
    skippedUploads = 0
    print("Inventory uploaded: " .. #items .. " items" .. (force and " (forced)" or ""))
end

local nextInventoryAt = 0 --uptime of the next upload; 0 means on the first loop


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
    if computer.uptime() >= nextInventoryAt then
        nextInventoryAt = computer.uptime() + INVENTORY_INTERVAL
        local ok, err = pcall(inventoryCycle)
        if not ok then
            print("Inventory ERROR: " .. tostring(err))
        end
    end

    --Sleep only what is left of the 60 s, so the inventory upload doesn't push the next craft post
    --past the server's 70 s window (that would reset every craft's stuck count).
    os.sleep(math.max(1, 60 - (computer.uptime() - loopStart)))
end
