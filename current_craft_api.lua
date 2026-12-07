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

--Amounts above this are sent as this. Without a cap, a huge amount (a long near 2^63) is written by the JSON
--library in rounded form, e.g. 9.2233720368548e+18, which is above the server's 2^63-1 limit and was refused.
--Note the library already rounds every amount from about 1e14 up to 14 significant digits (2^53 itself goes out
--as 9.007199254741e+15); that's fine, because the rounded value is still a whole number well below 2^63-1.
--The base's biggest fluid is 4503599627370495 mB (2^52 - 1, an "infinite" cell; checked in-game 2026-12-06).
local MAX_AMOUNT = 9007199254740992

--Returns a sendable amount, or nil for one that can't be right (negative, not a number).
local function cleanAmount(value)
    if type(value) ~= "number" or value ~= value or value < 0 then return nil end
    return math.min(math.floor(value), MAX_AMOUNT)
end

--Craft amounts (safeguard 2026-12-07: one craft over 2^31 blocked every craft post for 1.5 hours).
--Same cap as inventory, in both directions: a negative amount is kept (the server stores it, and dropping it
--would hide the craft), clamped at -MAX_AMOUNT so -inf can't reach the encoder. Only something that isn't a
--number at all (NaN, a string) is sent as missing; the server then skips just that CPU and logs why.
--Roll out the SERVER first (commit after 1e90d85): the older server refuses a missing amount for the whole post.
local function cleanCraftAmount(value)
    if type(value) ~= "number" or value ~= value then return nil end
    if value < 0 then return math.max(math.ceil(value), -MAX_AMOUNT) end
    return cleanAmount(value)
end

local function capSizes(stacks)
    if type(stacks) ~= "table" then return stacks end
    for _, stack in pairs(stacks) do
        if type(stack) == "table" then
            stack.size = cleanCraftAmount(stack.size)
        end
    end
    return stacks
end

--Setting up the function
local function getCpuCrafts()
    local cpus = component.me_interface.getCpus()
    local data = {}
    for _, cpu in ipairs(cpus) do
        --idle CPUs are skipped: each cpu method costs about 0.05 s and the server ignores idle entries
        if cpu.busy == true then
            --getting all the relevant data
            local activeItems = capSizes(cpu.cpu.activeItems())
            local finalOutput = cpu.cpu.finalOutput()
            if type(finalOutput) == "table" then
                finalOutput.size = cleanCraftAmount(finalOutput.size)
            end
            local isBusy = cpu.cpu.isBusy()
            local pendingItems = capSizes(cpu.cpu.pendingItems())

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

--Reads the network (items, then fluids) and keeps only entries in stock or craftable, slimmed down.
--Returns the list, how many entries are in stock, and how many of those are fluids.
local function readInventory()
    local raw = component.me_interface.getItemsInNetwork()
    local items = {}
    local inStock = 0
    local badItems = 0
    for i = 1, #raw do
        local entry = raw[i]
        local size = cleanAmount(entry.size)
        if size == nil then
            badItems = badItems + 1
        elseif size > 0 or entry.isCraftable then
            local item =
                {
                    ["name"]=entry.name,
                    ["damage"]=entry.damage,
                    ["label"]=entry.label,
                    ["size"]=size,
                    ["craftable"]=entry.isCraftable and true or false
                }
            --no tag means the key is left out (the server treats a missing tag as null)
            if entry.tag then
                item["tag"] = base64(entry.tag)
            end
            items[#items + 1] = item
            if size > 0 then
                inStock = inStock + 1
            end
        end
        if i % 500 == 0 then
            os.sleep(0) --yield so the computer is not "too long without yielding"
        end
    end
    if badItems > 0 then
        print("Inventory: skipped " .. badItems .. " item(s) with an invalid amount")
    end
    --Fluids: sizes are in mB, and craftable fluids with nothing stored come back with amount 0.
    --About 386 recipes are fluids and only show up here (probe 2026-12-06). If this call fails the
    --whole upload is skipped, so the dashboard never loses its fluids for a cycle.
    local fluids = component.me_interface.getFluidsInNetwork()
    local fluidStock, badAmounts = 0, 0
    for i = 1, #fluids do
        local entry = fluids[i]
        local amount = cleanAmount(entry.amount or entry.size or 0)
        if amount == nil then
            badAmounts = badAmounts + 1 --skipped, so one odd entry can't make the server refuse the whole upload
        elseif amount > 0 or entry.isCraftable then
            local fluid =
                {
                    ["kind"]="fluid", --needs the server from 2026-12-06 or later; older ones refuse the chunk
                    ["name"]=entry.name,
                    ["label"]=entry.label,
                    ["size"]=amount,
                    ["craftable"]=entry.isCraftable and true or false
                }
            --In-game (2026-12-06) fluids only reported hasTag, never the tag itself, so tagged variants of one
            --fluid share a key. Kept in case a tag does show up.
            if entry.tag then
                fluid["tag"] = base64(entry.tag)
            end
            items[#items + 1] = fluid
            if amount > 0 then
                inStock = inStock + 1
                fluidStock = fluidStock + 1
            end
        end
    end
    if badAmounts > 0 then
        print("Inventory: skipped " .. badAmounts .. " fluid(s) with an invalid amount")
    end
    return items, inStock, fluidStock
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
local lastFluidStock = nil --the fluid part of it: fluids are only ~8% of all entries, so the total alone
                           --would not notice a read that came back with no fluids at all
local skippedUploads = 0
local nextInventoryAt = 0 --uptime of the next upload; 0 means on the first loop
--The upload in progress, or nil. One upload takes about 7 chunks of ~10 s each (measured 2026-12-06),
--too long for one 60 s loop, so it is spread over several loops. The server keeps the
--snapshot open between requests, and the dashboard keeps showing the previous one until the commit.
local upload = nil

--Reads the inventory, runs the bad-read guard and opens a snapshot. Returns the new upload, or nil if skipped.
local function looksLikeBadRead(inStock, fluidStock)
    if lastInStock and inStock < lastInStock * DROP_LIMIT then return true end
    --only once there are enough fluids for a drop to mean something
    return lastFluidStock ~= nil and lastFluidStock >= 20 and fluidStock < lastFluidStock * DROP_LIMIT
end

local function startUpload()
    local items, inStock, fluidStock = readInventory()
    if looksLikeBadRead(inStock, fluidStock) then
        --looks like a bad read: wait and read once more
        print("Inventory: in-stock count dropped (" .. lastInStock .. " -> " .. inStock .. ", fluids " ..
            tostring(lastFluidStock) .. " -> " .. fluidStock .. "), re-reading")
        os.sleep(10)
        items, inStock, fluidStock = readInventory()
        if looksLikeBadRead(inStock, fluidStock) and skippedUploads < MAX_SKIPS then
            skippedUploads = skippedUploads + 1
            print("Inventory: still low (" .. inStock .. ", fluids " .. fluidStock .. "), skipped upload " ..
                skippedUploads .. "/" .. MAX_SKIPS)
            return nil
        end
    end
    --after MAX_SKIPS skips in a row it is probably a real big withdrawal: let it through
    local force = skippedUploads >= MAX_SKIPS
    local snapshotId = postJson(INVENTORY_BEGIN, {}).snapshot_id
    return {items=items, inStock=inStock, fluidStock=fluidStock, force=force, snapshotId=snapshotId,
            seq=0, first=1, failures=0, loops=0, sendTime=0, maxChunk=0, serverTime=0, serverReported=false}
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
    lastFluidStock = u.fluidStock
    skippedUploads = 0
    --"server" is the time the server itself reported per chunk; the rest of "avg" is network and this computer
    local perChunk = function(total) return u.seq > 0 and total / u.seq or 0 end
    local server = u.serverReported and string.format("%.1fs", perChunk(u.serverTime)) or "n/a"
    print(string.format("Inventory uploaded: %d items in %d chunks over %d loop(s), avg %.1fs / max %.1fs per chunk, server %s%s",
        #u.items, u.seq, u.loops, perChunk(u.sendTime), u.maxChunk, server, u.force and " (forced)" or ""))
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
        local ok, result = pcall(postJson, INVENTORY_CHUNK, {["snapshot_id"]=u.snapshotId, ["seq"]=u.seq, ["items"]=list})
        local took = computer.uptime() - t0
        if ok then
            u.sendTime = u.sendTime + took
            if tonumber(result.server_ms) then
                u.serverTime = u.serverTime + tonumber(result.server_ms) / 1000
                u.serverReported = true
            end
            u.maxChunk = math.max(u.maxChunk, took)
            u.seq = u.seq + 1
            u.first = u.first + CHUNK_SIZE
            u.failures = 0
            os.sleep(0)
        else
            u.failures = u.failures + 1
            if u.failures > CHUNK_RETRIES then
                upload = nil
                error("chunk " .. u.seq .. " failed: " .. tostring(result), 0)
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
