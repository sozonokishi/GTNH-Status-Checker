local component = require("component")
local internet = require("internet")
local json = require("json")
local os = require("os")
local computer = require("computer")
 

--Setting up configurations
local BASE_URL = "https://gtnh-craft-xh-ml.duckdns.org"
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
--Craft requests and cancels from the dashboard
local DONE_FILE = "/home/craft_commands.done" --commands (id@created_at) already run, so none runs twice (even after a restart)
local COMMAND_BUDGET = 5       --seconds per loop for running new commands and waiting on their calculation
local MAX_REQUEST = 9007199254740991 --2^53-1: largest amount one request may ask for; sent as client.max_request
local INT_MAX = 2147483647     --a larger amount is checked against the CPU after the start, see amountCutShort
--A failed request can read "not computing, not failed" for a moment (in-game probe 2026-12-24 first looked at
--0.10 s), so wait this long before the first look, and this long again before believing it is running.
local SETTLE_WAIT = 0.15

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
    local names = {} --every CPU name, idle ones too ("" = unnamed), so the server can spot duplicates
    for _, cpu in ipairs(cpus) do
        names[#names + 1] = cpu.name or ""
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
                    ["cpu_name"]=cpu.name --used to cancel a craft and to see when a requested one ends
                }
            )
        end
    end

    return data, names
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


--Craft requests and cancels
--
--The reply to the craft post may carry commands; what happened to them goes back in the next posts until the
--server lists the id in "acked". id@created_at is written to DONE_FILE before anything is started, so a command
--never runs twice, and an id the server hands out again (new created_at) is not mistaken for the old command.
--Anything that goes wrong is reported as "rejected", never as success.

local results = {}  --id -> result waiting for the server to acknowledge it
local jobs = {}     --id -> a crafting request that is still being calculated or crafted
local done = {}     --id@created_at -> {fp=what the command was, state, message, cpu_name} (mirrors DONE_FILE)
local latest = {}   --id -> the id@created_at seen last; results and jobs are kept by id and belong to that one
local ignoreMissing = false --whether this pack's request() takes the ignoreMissing argument

local function idKey(id)
    if type(id) == "number" and id == math.floor(id) then return string.format("%.0f", id) end
    if type(id) == "string" and id ~= "" and not id:find("%c") then return id end
    return nil
end

local function plain(text)
    return (tostring(text):gsub("[^\32-\126]", "?"):sub(1, 200))
end

local function loadDone()
    local file = io.open(DONE_FILE, "r")
    if not file then return end
    local text = file:read("*a") or ""
    file:close()
    for line in text:gmatch("[^\n]+") do
        local key, what, rest = line:match("^([^\t]+)\t([^\t]*)\t?(.*)$")
        if key == nil then
            done[line] = done[line] or {} --a cut-off line still counts as "already started"
        elseif what == "running" or what == "rejected" or what == "ended" then
            local cpuName, message = rest:match("^([^\t]*)\t(.*)$")
            done[key] = done[key] or {}
            done[key].state = what
            done[key].cpu_name = cpuName ~= "" and cpuName or nil
            done[key].message = message
        else
            done[key] = done[key] or {}
            if what == "start" then done[key].fp = rest end
        end
    end
end

--Returns true only if the line is really on disk.
local function appendDone(...)
    local ok, written = pcall(function(...)
        local file = assert(io.open(DONE_FILE, "a"))
        --the leading newline keeps a line that was cut off earlier from swallowing this one
        local good = file:write("\n" .. table.concat({...}, "\t") .. "\n") and file:flush()
        file:close()
        return good and true or false
    end, ...)
    return ok and written
end

local function report(key, id, state, message, cpuName)
    results[key] = {["id"]=id, ["state"]=state, ["message"]=message and plain(message) or "", ["cpu_name"]=cpuName}
    local full = latest[key]
    local entry = full and done[full]
    if state ~= "starting" and entry then
        entry.state, entry.message, entry.cpu_name = state, results[key].message, cpuName
        if not appendDone(full, state, (tostring(cpuName or ""):gsub("%c", " ")), results[key].message) then
            print("Commands: could not save the result of " .. key)
        end
    end
end

--"mod:item:3", "fluid:water", or "mod:item:3:<12 hex>" for an item with an NBT tag. CPU stacks never carry the
--tag, so also returns the key without it.
local function baseKey(itemKey)
    local base = itemKey:match("^(.+:%-?%d+):" .. string.rep("%x", 12) .. "$")
    if base then return base, true end
    return itemKey, false
end

local function stackKey(stack)
    if type(stack) ~= "table" or type(stack.name) ~= "string" then return nil end
    if stack.damage == nil then return "fluid:" .. stack.name end
    return stack.name .. ":" .. string.format("%.0f", stack.damage)
end

local function supportsIgnoreMissing(craftable)
    local ok, doc = pcall(function() return tostring(craftable.request) end)
    return ok and doc:find("ignoreMissing", 1, true) ~= nil
end

--Looks at one craftable's request() description. Returns true/false, or nil if there is no recipe to look at.
local function detectIgnoreMissing()
    local me = component.me_interface
    local raw = me.getItemsInNetwork()
    local tried = 0
    for i = 1, #raw do
        local entry = raw[i]
        if entry.isCraftable then
            local craftable = me.getCraftables({name=entry.name, damage=entry.damage})[1]
            if craftable then return supportsIgnoreMissing(craftable) end
            tried = tried + 1
            if tried >= 5 then break end
        end
        if i % 500 == 0 then os.sleep(0) end
    end
    return nil
end

--Busy CPUs per name, CPUs per name, and the CPU list. Uses getCpus() alone: a call on a CPU costs about
--0.05 s, the busy field costs nothing.
local function busySnapshot()
    local cpus = component.me_interface.getCpus()
    local busy, named = {}, {}
    for _, cpu in ipairs(cpus) do
        local name = cpu.name or ""
        named[name] = (named[name] or 0) + 1
        if cpu.busy == true then busy[name] = (busy[name] or 0) + 1 end
    end
    return busy, named, cpus
end

--The CPU that took a new job: the one that became busy since the request and is making the item. nil if unsure.
--Also returns that CPU and the amount it shows, but only when no other candidate was unreadable.
--Only newly busy CPUs are asked what they make. A job that had to be waited for (job.slow) asks every busy CPU
--instead: by then a CPU that was busy may have finished and taken this job, so any second match means unsure.
local function findCpu(job)
    local busy, named, cpus = busySnapshot()
    local claimed = {}
    for _, other in pairs(jobs) do
        if other ~= job and other.cpu_name then claimed[other.cpu_name] = true end
    end
    local found, object, size
    local blind = false --a candidate whose output can't be read: the job could be on it instead
    for _, cpu in ipairs(cpus) do
        local name = cpu.name or ""
        local newly = (busy[name] or 0) > (job.before[name] or 0)
        if cpu.busy == true and not claimed[name] and (newly or job.slow) then
            local ok, out = pcall(cpu.cpu.finalOutput) --needs a crafting monitor on the CPU
            if ok and stackKey(out) == job.base then
                --a second match, or one that can't be told apart by name, could be where the job really is
                if found or not newly or name == "" or named[name] ~= 1 then return nil end
                found, object, size = name, cpu.cpu, out.size
            elseif not ok or type(out) ~= "table" then
                blind = true
            end
        end
    end
    if blind then return found end
    return found, object, size
end

--True if the CPU shows that request() started far less than asked (an amount squeezed into 32 bits). The CPU
--shows what is LEFT to craft, so "less than asked" alone is normal once machines deliver. Only amounts above
--2^31-1 can be squeezed, and the result is then 2^31-1 or less. The 1% margin allows for early deliveries;
--what slips through it is at most 1% short.
local function amountCutShort(asked, shown)
    return asked > INT_MAX and shown <= INT_MAX and shown < asked - math.floor(asked / 100)
end

local function jobStatus(method)
    local ok, value, why = pcall(method)
    if not ok then error("cannot read the job status: " .. tostring(value), 0) end
    return value, why
end

--Looks at one job and reports what changed. hasFailed goes first: a failed job also says it was canceled.
--GTNH OpenComputers 1.12.71 (NetworkControl.scala, CraftingStatus): every world save sets the failed flag on
--any job that is still calculating or crafting, without changing its reason from "no link". So "failed, no link"
--is not a failure (real ones say "request failed (...)"); isCanceled/isDone read the real link and decide.
local function checkJob(key)
    local job = jobs[key]
    local function finish(state, message, cpuName)
        jobs[key] = nil
        report(key, job.id, state, message, cpuName)
    end
    --True if the job is calculated and has not failed, been canceled or finished; otherwise reports what it is.
    local function alive()
        if jobStatus(job.status.isComputing) then
            job.slow = true
            if not job.running then report(key, job.id, "starting", "calculating") end
            return
        end
        local failed, reason = jobStatus(job.status.hasFailed)
        if failed and reason ~= "no link" then
            return finish("rejected", tostring(reason) .. " - missing ingredients or no free CPU")
        end
        local canceled, why = jobStatus(job.status.isCanceled)
        if canceled then
            --"no link" here means there is no link at all: the job was reloaded from a save and lost it
            if why == "job lost" or why == "no link" then
                return finish("ended", "status lost when the computer reloaded; it may still be running, check the CPU list")
            end
            if job.running then return finish("ended", "cancelled", job.cpu_name) end
            return finish("rejected", "canceled" .. (type(why) == "string" and (": " .. why) or ""))
        end
        if jobStatus(job.status.isDone) then
            --done before it was ever seen running: a huge amount can't have been crafted that fast
            local doubt = (not job.running and job.amount > INT_MAX) and " (amount not checked, check the stock)" or ""
            return finish("ended", job.note .. "craft finished" .. doubt, job.cpu_name)
        end
        return true
    end
    local ok, err = pcall(function()
        if not alive() then return end
        if not job.running then
            os.sleep(SETTLE_WAIT)
            if not alive() then return end --a failure can show up late; look twice before saying "running"
            job.running = true
            local found, name, cpu, size = pcall(findCpu, job)
            job.cpu_name = found and name or nil
            if found and cpu and type(size) == "number" then
                if amountCutShort(job.amount, size) then
                    local ok, cancelled = pcall(cpu.cancel)
                    return finish("rejected", string.format("the game started %.0f, not the %.0f asked; %s", size,
                        job.amount, ok and cancelled == true and "cancelled" or "NOT cancelled, cancel it in-game"),
                        job.cpu_name)
                end
            elseif job.amount > INT_MAX then
                job.note = job.note .. "amount not checked; "
            end
            report(key, job.id, "running", job.note .. "crafting", job.cpu_name)
        end
        job.errors = 0
    end)
    if not ok then
        job.errors = job.errors + 1
        if job.errors >= 3 then
            if job.running then
                jobs[key] = nil --already reported as running; the server watches the CPU from here
            else
                finish("rejected", tostring(err) .. " - check in-game whether it started")
            end
        elseif not job.running then
            report(key, job.id, "starting", "calculating")
        end
    end
end

local function checkJobs()
    local keys = {}
    for key in pairs(jobs) do keys[#keys + 1] = key end
    for _, key in ipairs(keys) do
        local ok, err = pcall(checkJob, key)
        if not ok then print("Commands ERROR: " .. tostring(err)) end
    end
end

--Drops the section-sign formatting codes (colour, bold, ...) from a label.
local function stripFormat(label)
    return (label:gsub("\194\167[0-9a-fk-orA-FK-OR]", ""))
end

--The server's label ready to compare, or nil if it is missing or the JSON library did not decode it properly
--(a \uXXXX left in the text, or bytes that are not UTF-8).
local function readableLabel(label)
    if type(label) ~= "string" or label == "" then return nil end
    if label:find("\\u%x%x%x%x") or label:find("u00%x%x") or (utf8 and not utf8.len(label)) then return nil end
    return stripFormat(label)
end

--The one recipe for this item_key, or nil and why not. The label is only used for NBT items (tagged), to
--tell variants apart.
local function findCraftable(base, tagged, label)
    local fluid = base:match("^fluid:(.+)$")
    local name, damage = base:match("^(.+):(%-?%d+)$")
    local filter
    if fluid then
        filter = {name=fluid}
    elseif name then
        filter = {name=name, damage=tonumber(damage)}
    else
        return nil, "unreadable item key"
    end
    local list = component.me_interface.getCraftables(filter)
    if #list > 50 then return nil, "too many recipes match this item" end
    local wanted = nil
    if tagged then wanted = readableLabel(label) end
    local found, matches, named, namedMatches = nil, 0, nil, 0
    for i = 1, #list do
        local stack = list[i].getStack()
        --checked again here, so a filter the game ignored can never craft the wrong thing
        if stackKey(stack) == base and (fluid or stack.hasTag == nil or stack.hasTag == tagged) then
            found, matches = list[i], matches + 1
            if wanted and type(stack.label) == "string" and stripFormat(stack.label) == wanted then
                named, namedMatches = list[i], namedMatches + 1
            end
        end
    end
    if namedMatches == 1 then return named end
    if matches > 1 then return nil, "several recipes match (NBT variants), cannot tell them apart" end
    if matches == 1 then
        if wanted then return nil, "the only recipe has a different name (another NBT variant)" end
        return found
    end
    if fluid then return nil, "fluid requests not supported yet (no recipe found for this fluid)" end
    return nil, "no crafting recipe found for this item"
end

local function runRequest(key, id, payload, deadline)
    local amount = payload.amount
    --a JSON library may hand over a float: make a whole one an integer. The type is checked first, because
    --tointeger can also accept a string. (Lua 5.2 has no tointeger; a double is exact up to the cap.)
    if type(amount) == "number" and math.tointeger then amount = math.tointeger(amount) or amount end
    if type(amount) ~= "number" or amount ~= math.floor(amount) or amount < 1 or amount > MAX_REQUEST then
        return report(key, id, "rejected", string.format("amount must be a whole number from 1 to %d", MAX_REQUEST))
    end
    if type(payload.item_key) ~= "string" then return report(key, id, "rejected", "no item_key") end
    local base, tagged = baseKey(payload.item_key)
    local craftable, why = findCraftable(base, tagged, type(payload.label) == "string" and payload.label or nil)
    if not craftable then return report(key, id, "rejected", why) end

    ignoreMissing = supportsIgnoreMissing(craftable)
    local args, note = {math.floor(amount), true, ""}, ""
    if ignoreMissing then
        args[4] = payload.ignore_missing == true
    elseif payload.ignore_missing == true then
        note = "ignore-missing not supported here, used standard mode; "
    end
    local before = busySnapshot()
    local ok, status, reason = pcall(craftable.request, table.unpack(args))
    if not ok or not status then
        return report(key, id, "rejected", "request refused: " .. tostring(ok and reason or status))
    end
    jobs[key] = {id=id, status=status, base=base, before=before, note=note, errors=0, amount=args[1]}
    os.sleep(SETTLE_WAIT)
    while true do
        checkJob(key)
        local job = jobs[key]
        if not job or job.running or computer.uptime() >= deadline then return end
        os.sleep(0.5)
    end
end

local function runCancel(key, id, payload)
    local cpuName, itemKey = payload.cpu_name, payload.item_key
    if type(cpuName) ~= "string" or cpuName == "" then return report(key, id, "rejected", "no CPU name") end
    if type(itemKey) ~= "string" then return report(key, id, "rejected", "no item_key") end
    local found, matches = nil, 0
    for _, cpu in ipairs(component.me_interface.getCpus()) do
        if cpu.name == cpuName then found, matches = cpu, matches + 1 end
    end
    if matches == 0 then return report(key, id, "rejected", "no CPU has that name") end
    if matches > 1 then return report(key, id, "rejected", "several CPUs have that name") end
    if found.busy ~= true then return report(key, id, "rejected", "that CPU is not crafting anything") end
    local output, why = found.cpu.finalOutput()
    if type(output) ~= "table" then
        return report(key, id, "rejected", "cannot see what that CPU is crafting: " .. tostring(why))
    end
    local base, tagged = baseKey(itemKey)
    local wanted = nil
    if tagged then wanted = readableLabel(payload.label) end
    if stackKey(output) ~= base
        or (wanted and (type(output.label) ~= "string" or stripFormat(output.label) ~= wanted)) then
        return report(key, id, "rejected", "that CPU is now crafting something else")
    end
    if found.cpu.cancel() == true then return report(key, id, "ended", "cancelled") end
    return report(key, id, "rejected", "the game did not cancel it (the CPU had nothing to cancel)")
end

local function handleCommand(command, deadline)
    if type(command) ~= "table" then return end
    local id = command.id
    local key = idKey(id)
    if key == nil then return end
    local payload = type(command.payload) == "table" and command.payload or {}
    --the server reuses ids after a database reset, so created_at is part of what identifies a command
    local created = command.created_at
    if type(created) ~= "string" or created == "" or created:find("%c") then
        jobs[key], latest[key] = nil, nil
        results[key] = {["id"]=id, ["state"]="rejected", ["message"]="command has no created_at; not run"}
        return
    end
    local full = key .. "@" .. created
    if latest[key] ~= full then
        --another command under the same id: nothing known about the earlier one may be reported for this one
        jobs[key], results[key] = nil, nil
        latest[key] = full
    end
    local fp = plain(tostring(command.kind) .. "|" .. tostring(payload.item_key) .. "|" ..
        tostring(command.kind == "cancel" and payload.cpu_name or idKey(payload.amount) or payload.amount))

    local old = done[full]
    if old then --already started once: never run it again, only repeat what is known about it
        if old.fp and old.fp ~= fp then
            results[key] = {["id"]=id, ["state"]="rejected", ["cpu_name"]=nil,
                ["message"]="this command id was already used for another command; not run"}
        elseif jobs[key] and not jobs[key].running then
            report(key, id, "starting", "calculating")
        elseif old.state then
            results[key] = {["id"]=id, ["state"]=old.state, ["message"]=old.message or "", ["cpu_name"]=old.cpu_name}
        elseif command.kind == "request" then
            report(key, id, "running", "started, result unknown")
        else
            report(key, id, "rejected", "cancel was started but the result is unknown; check the CPU in-game")
        end
        return
    end
    --out of time: leave it for the next loop (the server sends it again)
    if computer.uptime() >= deadline then return end

    if not appendDone(full, "start", fp) then
        report(key, id, "rejected", "could not write " .. DONE_FILE .. ", so it was not run")
        return
    end
    done[full] = {fp=fp}
    local ok, err = pcall(function()
        if command.kind == "request" then
            runRequest(key, id, payload, deadline)
        elseif command.kind == "cancel" then
            runCancel(key, id, payload)
        else
            report(key, id, "rejected", "unknown command kind")
        end
    end)
    if not ok and not jobs[key] then report(key, id, "rejected", "script error: " .. tostring(err)) end
end

--Takes the decoded reply of the craft post: forgets acknowledged results, then runs the commands.
local function commandStep(reply)
    if type(reply.acked) == "table" then
        for _, id in pairs(reply.acked) do
            local key = idKey(id)
            if key then results[key] = nil end
        end
    end
    if type(reply.commands) ~= "table" then return end
    local deadline = computer.uptime() + COMMAND_BUDGET
    for _, command in ipairs(reply.commands) do
        local ok, err = pcall(handleCommand, command, deadline)
        if not ok then print("Commands ERROR: " .. tostring(err)) end
    end
end

--An empty list is written out by hand, since json libraries differ on how they encode an empty table.
local function jsonList(list)
    if #list == 0 then return "[]" end
    return json.encode(list)
end

--The body of the craft post. `cpus` is the already encoded list.
local function craftBody(cpus, names)
    local keys = {}
    for key in pairs(results) do keys[#keys + 1] = key end
    table.sort(keys)
    local list = {}
    for _, key in ipairs(keys) do list[#list + 1] = results[key] end
    return '{"cpus":' .. cpus .. ',"cpu_names":' .. jsonList(names) ..
        ',"client":{"version":2,"ignore_missing":' .. tostring(ignoreMissing) ..
        ',"max_request":' .. string.format("%d", MAX_REQUEST) .. '}' .. --%d: never rounded or in exponent form
        ',"command_results":' .. jsonList(list) .. '}'
end


--Main script
loadDone()
do
    local ok, supported = pcall(detectIgnoreMissing)
    ignoreMissing = ok and supported == true
    print("Ignore-missing requests: " ..
        ((not ok or supported == nil) and "unknown (no recipe to check)" or supported and "supported" or "not supported"))
end

while true do
    local loopStart = computer.uptime()
    checkJobs() --before the CPUs are read, so a "running" result never goes out with an older CPU list
    local data, names = getCpuCrafts()
    print('got data')
    local payload = craftBody(dataSerializer(data), names)
    print('got payload')

    local success, response = pcall(sendPayload, payload)

    if success == true and response:find('"Success"', 1, true) then
        print("Completed sending information")
        local ok, err = pcall(function() commandStep(json.decode(response)) end)
        if not ok then print("Commands ERROR: " .. tostring(err)) end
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
