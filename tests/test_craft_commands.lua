--Mock tests for the craft request/cancel part of current_craft_api.lua. No game needed (Lua 5.3+).
--Run from the repo root:  lua tests/test_craft_commands.lua
--The mocks follow the OpenComputers source as read, not observed in-game.

--------------------------------------------------------------------------------- tiny JSON (arrays/objects only)
local json = {}
function json.encode(v)
    local t = type(v)
    if t == "string" then return '"' .. v:gsub('[%c"\\]', function(c) return string.format("\\u%04x", c:byte()) end) .. '"' end
    if t == "number" or t == "boolean" then return tostring(v) end
    local out = {}
    if #v > 0 or next(v) == nil then
        for i = 1, #v do out[i] = json.encode(v[i]) end
        return "[" .. table.concat(out, ",") .. "]"
    end
    for k, x in pairs(v) do out[#out + 1] = json.encode(tostring(k)) .. ":" .. json.encode(x) end
    return "{" .. table.concat(out, ",") .. "}"
end
function json.decode(s)
    local pos = 1
    local function ws() pos = s:find("%S", pos) or #s + 1 end
    local function value()
        ws()
        local c = s:sub(pos, pos)
        if c == '"' then
            local out = {}
            pos = pos + 1
            while s:sub(pos, pos) ~= '"' do
                if s:sub(pos, pos) == "\\" then
                    if s:sub(pos + 1, pos + 1) == "u" then
                        out[#out + 1] = utf8.char(tonumber(s:sub(pos + 2, pos + 5), 16)); pos = pos + 6
                    else out[#out + 1] = s:sub(pos + 1, pos + 1); pos = pos + 2 end
                else out[#out + 1] = s:sub(pos, pos); pos = pos + 1 end
                assert(pos <= #s, "bad string")
            end
            pos = pos + 1
            return table.concat(out)
        elseif c == "[" or c == "{" then
            local close, t = c == "[" and "]" or "}", {}
            pos = pos + 1; ws()
            if s:sub(pos, pos) == close then pos = pos + 1 return t end
            repeat
                if c == "[" then t[#t + 1] = value()
                else local k = value(); ws(); pos = pos + 1; t[k] = value() end
                ws()
                local sep = s:sub(pos, pos); pos = pos + 1
            until sep == close
            return t
        elseif s:find("^true", pos) then pos = pos + 4 return true
        elseif s:find("^false", pos) then pos = pos + 5 return false
        elseif s:find("^null", pos) then pos = pos + 4 return nil
        end
        local n = s:match("^%-?[%d%.eE%+%-]+", pos)
        pos = pos + #n
        return math.tointeger(tonumber(n)) or tonumber(n)
    end
    return value()
end

--------------------------------------------------------------------------------- fake world
local NEW_DOC = "function([amount:number[, prioritizePower:boolean[, cpuName:string[, ignoreMissing:boolean]]]])"
local OLD_DOC = "function([amount:number[, prioritizePower:boolean[, cpuName:string]]])"

local function callable(doc, f)
    return setmetatable({}, {__call=function(_, ...) return f(...) end, __tostring=function() return doc end})
end

local function newWorld(opts)
    opts = opts or {}
    local w = {files={}, clock=0, posts={}, replies={}, requests={}, cancels=0, doc=opts.doc or NEW_DOC,
        cpus={}, recipes={}, mode="ok", computingUntil=0, finished=false, canceled=false, writeFails=false,
        takes=1, failLag=0, reads=0, looks={}}

    function w.addCpu(name, output)
        local cpu = {name=name, output=output}
        cpu.object = {
            finalOutput=function()
                w.reads = w.reads + 1
                if cpu.noMonitor then return nil, "No crafting monitor" end
                if not cpu.output then return nil, "Nothing is crafted" end
                return {name=cpu.output.name, damage=cpu.output.damage, label=cpu.output.label,
                    size=cpu.size or w.asked or 1}
            end,
            cancel=function()
                w.cancels = w.cancels + 1
                if not cpu.output then return false end
                cpu.output = nil
                return true
            end,
            activeItems=function() return {} end,
            pendingItems=function() return {} end,
            isBusy=function() return cpu.output ~= nil end,
        }
        w.cpus[#w.cpus + 1] = cpu
        return cpu
    end

    function w.addRecipe(stack)
        local craftable = {getStack=function() return stack end}
        craftable.request = callable(w.doc, function(...)
            w.requests[#w.requests + 1] = table.pack(...)
            w.asked = ...
            --the done-file must already hold the id when request() runs
            w.doneAtRequest = w.files["/home/craft_commands.done"]
            if w.mode == "refuse" then return nil, "no controller" end
            if w.makeStatus then return w.makeStatus(stack) end
            local started, at = false, w.clock
            local function computing()
                if w.clock < w.computingUntil then return true end
                if not started then
                    started = true
                    if w.mode == "ok" then w.cpus[w.takes].output = stack end
                    if w.onStart then w.onStart(stack) end
                end
                return false
            end
            local function failed() return w.lateFail or (w.mode == "fail" and w.clock >= at + w.failLag) end
            return {
                isComputing=computing,
                hasFailed=function()
                    w.looks[#w.looks + 1] = w.clock - at
                    return failed(), failed() and "request failed (missing resources?)" or "no link"
                end,
                isCanceled=function() return failed() or w.canceled end,
                isDone=function() return w.finished end,
            }
        end)
        w.recipes[#w.recipes + 1] = {stack=stack, craftable=craftable}
    end

    local me = {}
    function me.getCpus()
        local out = {}
        for _, c in ipairs(w.cpus) do out[#out + 1] = {name=c.name, busy=c.output ~= nil, cpu=c.object} end
        return out
    end
    function me.getCraftables(filter)
        local out = {}
        for _, r in ipairs(w.recipes) do
            local match = true
            for k, v in pairs(filter or {}) do if r.stack[k] ~= v then match = false end end
            if match then out[#out + 1] = r.craftable end
        end
        return out
    end
    function me.getItemsInNetwork()
        local out = {}
        for _, r in ipairs(w.recipes) do
            if r.stack.damage then
                out[#out + 1] = {name=r.stack.name, damage=r.stack.damage, label=r.stack.label, size=1, isCraftable=true}
            end
        end
        return out
    end
    function me.getFluidsInNetwork() return {} end
    w.me = me
    return w
end

--Starts the script (a "boot"). Each step() runs one main loop; the files survive a new boot, memory does not.
local function boot(w)
    local env = setmetatable({}, {__index=_G})
    local fakeOs = setmetatable({sleep=function(s)
        w.clock = w.clock + s
        if s == 0.5 then w.waits = (w.waits or 0) + 1 end --polling a new request
        if s >= 20 then coroutine.yield() end --the end-of-loop sleep
    end}, {__index=os})
    local modules = {
        component={me_interface=w.me},
        computer={uptime=function() w.clock = w.clock + 0.01 return w.clock end},
        json=w.json or json, os=fakeOs,
        internet={request=function(url, body)
            local reply = {status="Success", snapshot_id="s"}
            if url:find("update-crafts", 1, true) then
                local sent = json.decode(body)
                sent.raw = body
                sent.at = w.clock
                w.posts[#w.posts + 1] = sent
                local extra = table.remove(w.replies, 1)
                if extra == "http error" then error("HTTP 500") end
                for k, v in pairs(extra or {}) do reply[k] = v end
            end
            local text, sentOnce = json.encode(reply), false
            return function() if not sentOnce then sentOnce = true return text end end
        end},
    }
    env.require = function(name) return assert(modules[name], name) end
    env.print = function() end
    env.io = {open=function(path, mode)
        if path == "/home/craft_api.key" then return {read=function() return "test-key" end, close=function() end} end
        if mode == "r" then
            if not w.files[path] then return nil, path end
            return {read=function() return w.files[path] end, close=function() end}
        end
        if w.writeFails then return nil, "not enough space" end
        local handle = {}
        function handle:write(text) w.files[path] = (w.files[path] or "") .. text return self end
        function handle:flush() return self end
        function handle:close() end
        return handle
    end}
    local main = coroutine.create(assert(loadfile("current_craft_api.lua", "t", env)))
    return function(reply)
        w.replies[#w.replies + 1] = reply or {}
        local ok, err = coroutine.resume(main)
        assert(ok, debug.traceback(main, tostring(err)))
        assert(coroutine.status(main) == "suspended", "the script stopped")
        return w.posts[#w.posts]
    end
end

--------------------------------------------------------------------------------- helpers
local PLATE = {name="gregtech:gt.metaitem.01", damage=17305, label="Titanium Plate", hasTag=false}
local function standard(opts)
    local w = newWorld(opts)
    w.addCpu("main")
    w.addCpu("")
    w.addRecipe(PLATE)
    return w
end
local TS = "2026-12-24T10:00:00.000001Z"
local function request(id, extra, created)
    local p = {item_key="gregtech:gt.metaitem.01:17305", label="Titanium Plate", amount=64, ignore_missing=false}
    for k, v in pairs(extra or {}) do p[k] = v end
    return {commands={{id=id, kind="request", payload=p, created_at=created or TS}}}
end
local function cancel(id, cpu, key)
    return {commands={{id=id, kind="cancel", created_at=TS,
        payload={cpu_name=cpu, item_key=key or "gregtech:gt.metaitem.01:17305"}}}}
end
local function result(post, id)
    for _, r in ipairs(post.command_results) do if r.id == id then return r end end
end
local function expect(post, id, state, pattern)
    local r = result(post, id)
    assert(r, "no result for " .. tostring(id))
    assert(r.state == state, "state " .. r.state .. " (" .. tostring(r.message) .. "), expected " .. state)
    if pattern then assert(r.message:find(pattern, 1, true), "message: " .. r.message) end
    return r
end

local tests, failures = {}, 0
local function test(name, f) tests[#tests + 1] = {name, f} end

--------------------------------------------------------------------------------- tests
test("body shape: new form, empty lists stay lists", function()
    local w = standard()
    local post = boot(w)()
    assert(post.raw:find('"cpus":[]', 1, true) and post.raw:find('"command_results":[]', 1, true), post.raw)
    assert(#post.cpu_names == 2 and post.cpu_names[1] == "main" and post.cpu_names[2] == "")
    assert(post.client.version == 2 and post.client.ignore_missing == true)
end)

test("ignoreMissing detection: supported, not supported, no recipes", function()
    assert(boot(standard())().client.ignore_missing == true)
    assert(boot(standard({doc=OLD_DOC}))().client.ignore_missing == false)
    assert(boot(newWorld())().client.ignore_missing == false)
end)

test("request succeeds: id on disk first, explicit args, running with CPU name, then ended", function()
    local w = standard()
    local step = boot(w)
    step(request(1))
    assert(#w.requests == 1 and w.doneAtRequest:find("1@" .. TS .. "\tstart", 1, true))
    local a = w.requests[1]
    assert(a.n == 4 and a[1] == 64 and a[2] == true and a[3] == "" and a[4] == false)
    local post = step()
    assert(expect(post, 1, "running").cpu_name == "main")
    assert(#post.cpus == 1 and post.cpus[1].cpu_name == "main") --same post shows the CPU busy
    step({acked={1}})
    w.finished = true
    expect(step(), 1, "ended", "craft finished")
end)

test("ignore_missing: passed only when supported", function()
    local w = standard()
    boot(w)(request(1, {ignore_missing=true}))
    assert(w.requests[1][4] == true)
    local old = standard({doc=OLD_DOC})
    local step = boot(old)
    step(request(1, {ignore_missing=true}))
    assert(old.requests[1].n == 3)
    expect(step(), 1, "running", "standard mode")
end)

test("request fails: rejected with the game's reason and a hint, never success", function()
    local w = standard()
    w.mode = "fail"
    local step = boot(w)
    step(request(2))
    local r = expect(step(), 2, "rejected", "request failed (missing resources?)")
    assert(r.message:find("no free CPU", 1, true))
    w.mode = "refuse"
    step(request(3))
    expect(step(), 3, "rejected", "no controller")
end)

test("computing across loops: starting, then running; no long block", function()
    local w = standard()
    local step = boot(w)
    step()
    w.computingUntil = w.clock + 200
    local before = #w.posts
    step(request(4))
    local post = step()
    assert(#w.posts == before + 2)
    assert(w.waits >= 8 and w.waits <= 10, "waited " .. w.waits * 0.5 .. " s for one command")
    assert(math.abs(post.at - w.posts[#w.posts - 1].at - 60) < 1, "posts are not 60 s apart")
    expect(post, 4, "starting")
    step()
    step()
    step()
    assert(expect(step(), 4, "running").cpu_name == "main")
    assert(#w.requests == 1)
end)

test("results are resent until acked", function()
    local w = standard()
    local step = boot(w)
    step(request(5))
    expect(step(), 5, "running")
    expect(step("http error"), 5, "running")
    expect(step(), 5, "running")
    step({acked={5}})
    assert(not result(step(), 5))
end)

test("done-file: never runs an id twice, also after a restart", function()
    local w = standard()
    local step = boot(w)
    step(request(6))
    step(request(6))
    assert(#w.requests == 1)
    local again = boot(w)
    again(request(6))
    assert(#w.requests == 1)
    assert(expect(again(), 6, "running").cpu_name == "main")
    --started but no result on disk (restart in the middle)
    w.files["/home/craft_commands.done"] = "\n7@" .. TS .. "\tstart\trequest|gregtech:gt.metaitem.01:17305|64\n"
    local third = boot(w)
    third(request(7))
    assert(#w.requests == 1)
    expect(third(), 7, "running", "started, result unknown")
    third(cancel(8, "main"))
    w.files["/home/craft_commands.done"] = "\n9@" .. TS .. "\tstart\tcancel|x|main\n10@" .. TS .. "\tsta"
    local fourth = boot(w)
    fourth({commands={{id=9, kind="cancel", created_at=TS, payload={cpu_name="main", item_key="x"}}, request(10).commands[1]}})
    local post = fourth()
    expect(post, 9, "rejected", "unknown")
    assert(#w.requests == 1) --a cut-off line still counts as started
end)

test("done-file: a reused id with another command is not run", function()
    local w = standard()
    local step = boot(w)
    step(request(11))
    step(request(11, {amount=1}))
    expect(step(), 11, "rejected", "already used")
    assert(#w.requests == 1)
end)

test("same id, new created_at: runs as new; same pair is deduped across restart", function()
    local w = standard()
    --an old id-only line, and junk, must not get in the way
    w.files["/home/craft_commands.done"] = "\n13\tstart\tx\n13\trunning\tmain\tcrafting\njunk\n"
    local step = boot(w)
    step(request(13))
    assert(#w.requests == 1)
    w.mode = "refuse" --only the new request; the old job must stay healthy
    w.cpus[1].output = nil
    step(request(13, nil, "2026-12-25T00:00:00Z"))
    assert(#w.requests == 2)
    expect(step(), 13, "rejected", "no controller")
    local again = boot(w)
    again(request(13, nil, "2026-12-25T00:00:00Z"))
    assert(#w.requests == 2)
    expect(again(), 13, "rejected", "no controller")
    again(request(13))
    assert(#w.requests == 2)
    expect(again(), 13, "running")
end)

test("a new command under a reused id never gets the old one's job or result", function()
    local w = standard()
    local step = boot(w)
    step(request(14))
    expect(step(), 14, "running")
    w.computingUntil = 1e9
    local commands = {request(15).commands[1], request(14, nil, "later").commands[1]}
    step({commands=commands}) --15 uses up the time, so the new 14 is not started yet
    local before = #w.posts
    w.finished = true
    local post = step()
    assert(#w.posts == before + 1 and not result(post, 14), "old result reported under the new command")
end)

test("no created_at: rejected, not run", function()
    local w = standard()
    local step = boot(w)
    local command = request(16).commands[1]
    command.created_at = nil
    step({commands={command}})
    expect(step(), 16, "rejected", "created_at")
    assert(#w.requests == 0 and not w.files["/home/craft_commands.done"])
end)

test("labels: ignored without a tag; formatting stripped; unreadable falls back to a unique match", function()
    local w = standard()
    w.addRecipe({name="mod:wand", damage=0, label="\194\167aGreen Wand", hasTag=true})
    w.addRecipe({name="mod:pair", damage=0, label="Pair A", hasTag=true})
    w.addRecipe({name="mod:pair", damage=0, label="Pair B", hasTag=true})
    local step = boot(w)
    local id = 100
    local function run(key, label)
        id = id + 1
        step(request(id, {item_key=key, label=label}))
        return result(step(), id)
    end
    local wand, pair = "mod:wand:0:0123456789ab", "mod:pair:0:0123456789ab"
    --untagged: whatever the label says
    run("gregtech:gt.metaitem.01:17305", "\\u00a7aSomething else")
    assert(#w.requests == 1)
    for _, label in ipairs({"\194\167aGreen Wand", "Green Wand", "\194\167cGreen Wand", "\\u00a7aGreen Wand",
        "u00a7aGreen Wand", "\167aGreen Wand", ""}) do
        local n = #w.requests
        run(wand, label)
        assert(#w.requests == n + 1, "not requested: " .. tostring(label))
    end
    local n = #w.requests
    assert(run(wand, "Red Wand").state == "rejected")
    for _, label in ipairs({"\\u00a7aPair A", "Pair C", ""}) do
        local r = run(pair, label)
        assert(r.state == "rejected" and r.message:find("several", 1, true), r.message)
    end
    assert(#w.requests == n)
    run(pair, "\194\1679Pair B")
    assert(#w.requests == n + 1)
end)

test("cancel compares a tagged label without formatting, and tolerates an unreadable one", function()
    local w = standard()
    local step = boot(w)
    local key = "gregtech:gt.metaitem.01:17305:0123456789ab"
    local function run(id, label)
        w.cpus[1].output = {name=PLATE.name, damage=PLATE.damage, label="\194\167aTitanium Plate"}
        local c = cancel(id, "main", key)
        c.commands[1].payload.label = label
        step(c)
        return result(step(), id).state
    end
    assert(run(110, "Other Plate") == "rejected")
    assert(run(111, "Titanium Plate") == "ended")
    assert(run(112, "\\u00a7aTitanium Plate") == "ended")
end)

test("done-file cannot be written: nothing runs", function()
    local w = standard()
    local step = boot(w)
    w.writeFails = true
    step(request(12))
    assert(#w.requests == 0)
    expect(step(), 12, "rejected", "could not write")
end)

test("request validation and lookup", function()
    local w = standard()
    w.addRecipe({name="mod:wand", damage=0, label="Wand A", hasTag=true})
    w.addRecipe({name="mod:wand", damage=0, label="Wand B", hasTag=true})
    w.addRecipe({name="mod:wand", damage=0, label="Wand B", hasTag=true})
    w.addRecipe({name="molten.iron", label="Molten Iron"})
    local step = boot(w)
    local function run(id, extra)
        step(request(id, extra))
        return step()
    end
    for i, amount in ipairs({0, -1, 1.5, 9007199254740992, "5"}) do expect(run(20 + i, {amount=amount}), 20 + i, "rejected", "amount") end
    expect(run(30, {item_key="mod:nothing:0"}), 30, "rejected", "no crafting recipe")
    expect(run(31, {item_key="mod:wand:0:0123456789ab", label="Wand B"}), 31, "rejected", "several")
    expect(run(32, {item_key="fluid:water", label="Water"}), 32, "rejected", "fluid requests not supported yet")
    assert(#w.requests == 0)
    run(33, {item_key="mod:wand:0:0123456789ab", label="Wand A"})
    run(34, {item_key="fluid:molten.iron", label="Molten Iron", amount=1000})
    assert(#w.requests == 2 and w.requests[2][1] == 1000)
end)

local CAP = 9007199254740991

test("client block: max_request is written as an exact integer", function()
    local post = boot(standard())()
    assert(post.raw:find('"max_request":9007199254740991}', 1, true), post.raw)
    assert(post.client.max_request == CAP and post.client.version == 2)
end)

test("large amounts reach request() as exact integers, up to the cap", function()
    for _, float in ipairs({false, true}) do --a decoder that gives integers, and one that gives floats
        local w = standard()
        if float then
            w.json = {encode=json.encode, decode=function(s)
                local reply = json.decode(s)
                for _, c in ipairs(reply.commands or {}) do c.payload.amount = c.payload.amount + 0.0 end
                return reply
            end}
        end
        local step = boot(w)
        for i, amount in ipairs({2147483653, 100000000000001, CAP}) do
            step(request(60 + i, {amount=amount}))
            local sent = w.requests[i][1]
            assert(math.type(sent) == "integer" and sent == amount, tostring(sent))
            w.cpus[1].output = nil --free the CPU for the next one
        end
        --over the cap: written into the reply by hand, since tostring() would round a float
        for i, over in ipairs({CAP + 1, CAP + 2}) do
            step(request(70 + i, {amount=over}))
            expect(step(), 70 + i, "rejected", "from 1 to 9007199254740991")
        end
        assert(#w.requests == 3)
    end
end)

--one large request on a fresh world; `shown` is what the CPU says it is crafting
local function large(amount, shown, prepare)
    local w = standard()
    w.cpus[1].size = shown
    if prepare then prepare(w) end
    local step = boot(w)
    step(request(80, {amount=amount}))
    w.commandReads = w.reads --the next loop reads every busy CPU for the post
    return w, step()
end

test("large amount cut short by the game: cancelled and rejected, never running", function()
    for _, case in ipairs({{4294967301, 2147483647}, {4294967301, 5}, {CAP, 2147483647}, {3000000000, -1294967296}}) do
        local w, post = large(case[1], case[2])
        local r = expect(post, 80, "rejected", string.format("the game started %.0f, not the %.0f asked; cancelled",
            case[2], case[1]))
        assert(r.cpu_name == "main" and w.cancels == 1 and w.cpus[1].output == nil and w.commandReads == 1)
        assert(w.files["/home/craft_commands.done"]:find("\trejected\t", 1, true))
    end
    local w, post = large(4294967301, 5, function(w) w.cpus[1].object.cancel = function() return false end end)
    expect(post, 80, "rejected", "NOT cancelled")
end)

test("large amount: batch round-up, early deliveries and small requests are left alone", function()
    for _, case in ipairs({{3000000000, 3000000352}, {3000000000, 2999000000}, {4294967301, 2147483648},
            {2147483653, 2147483000}, {100000, 100352}, {100000, 5}}) do
        local w, post = large(case[1], case[2])
        local r = expect(post, 80, "running")
        assert(w.cancels == 0 and w.commandReads == 1 and not r.message:find("not checked", 1, true), r.message)
    end
end)

test("large amount: an unreadable CPU means no cancel, and says so", function()
    local w, post = large(4294967301, 5, function(w) w.cpus[1].noMonitor = true end)
    expect(post, 80, "running", "amount not checked")
    assert(w.cancels == 0)
    --ours has no monitor while something else starts a small craft of the same item: that one is not touched
    w, post = large(4294967301, nil, function(w)
        w.cpus[1].noMonitor = true
        local other = w.addCpu("maintainer")
        other.size = 64
        w.onStart = function(stack) other.output = stack end
    end)
    expect(post, 80, "running", "amount not checked")
    assert(w.cancels == 0)
end)

test("cancel: every check, then ended", function()
    local w = standard()
    local step = boot(w)
    local function run(id, cpu, key)
        step(cancel(id, cpu, key))
        return step()
    end
    expect(run(40, "gone"), 40, "rejected", "no CPU has that name")
    expect(run(41, "main"), 41, "rejected", "not crafting")
    w.cpus[1].output = PLATE
    expect(run(42, "main", "mod:other:0"), 42, "rejected", "something else")
    w.cpus[1].noMonitor = true
    expect(run(43, "main"), 43, "rejected", "No crafting monitor")
    w.cpus[1].noMonitor = false
    local twin = w.addCpu("main", PLATE)
    expect(run(44, "main"), 44, "rejected", "several CPUs")
    twin.name = "other"
    expect(run(45, ""), 45, "rejected", "no CPU name")
    assert(w.cancels == 0)
    expect(run(46, "main"), 46, "ended", "cancelled")
    assert(w.cancels == 1 and w.cpus[1].output == nil)
    w.cpus[1].output = PLATE
    step(cancel(46, "main"))
    assert(w.cancels == 1)
end)

test("errors inside a command do not stop the loop", function()
    local w = standard()
    local step = boot(w)
    w.me.getCraftables = function() error("boom") end
    step(request(50))
    expect(step(), 50, "rejected", "boom")
    step({commands={{id=51, kind="explode", created_at=TS}, {kind="request"}, "junk"}, acked="junk"})
    expect(step(), 51, "rejected", "unknown command")
end)

test("late failure: never reported running", function()
    for _, lag in ipairs({0.05, 0.12, 0.25}) do
        local w = standard()
        w.mode, w.failLag = "fail", lag
        local step = boot(w)
        step(request(60))
        expect(step(), 60, "rejected", "missing resources?")
        --the next loop would overwrite a wrong "running" before posting it, so look at the done-file
        assert(not w.files["/home/craft_commands.done"]:find("60@" .. TS .. "\trunning", 1, true), "saved as running, lag " .. lag)
        for _, post in ipairs(w.posts) do
            local r = result(post, 60)
            assert(not r or r.state ~= "running", "reported running with failure lag " .. lag)
        end
    end
end)

test("running only after two looks 0.1 s apart, the first not at once", function()
    local w = standard()
    local step = boot(w)
    step(request(61))
    assert(#w.looks == 2 and w.looks[1] >= 0.15 and w.looks[2] - w.looks[1] >= 0.1,
        #w.looks .. " looks: " .. table.concat(w.looks, " "))
    expect(step(), 61, "running")
end)

test("fails after running: rejected with the reason, also after ack and restart", function()
    local w = standard()
    local step = boot(w)
    step(request(62))
    expect(step({acked={62}}), 62, "running")
    assert(not result(step(), 62))
    w.lateFail = true
    w.cpus[1].output = nil
    expect(step(), 62, "rejected", "missing resources?")
    local again = boot(w)
    again(request(62))
    expect(again(), 62, "rejected", "missing resources?")
    assert(#w.requests == 1)
end)

local function crowded(n)
    local w = standard()
    for i = 1, n do w.addCpu("busy" .. i, {name="mod:other", damage=0}) end
    return w
end

test("cost: a request asks only the newly busy CPU what it makes", function()
    local w = crowded(30)
    local step = boot(w)
    step()
    w.reads = 0
    step(request(63))
    --30 reads are the loop's own CPU list, 1 is the attribution
    assert(w.reads == 31, w.reads .. " reads")
    assert(expect(step(), 63, "running").cpu_name == "main")
end)

test("attribution: name only when unambiguous", function()
    local function run(setup)
        local w = crowded(3)
        setup(w)
        local step = boot(w)
        step(request(64))
        local post
        for _ = 1, 4 do post = step() end
        return expect(post, 64, "running").cpu_name, w
    end
    --an older craft of the same item does not hide the new one
    assert(run(function(w) w.cpus[3].output = PLATE end) == "main")
    --two CPUs started it at once
    assert(run(function(w) w.onStart = function(s) w.addCpu("twin", s) end end) == nil)
    --the job may be on the unnamed CPU
    assert(run(function(w) w.takes = 2 w.onStart = function(s) w.addCpu("other", s) end end) == nil)
    --no new CPU matches
    assert(run(function(w) w.onStart = function() w.cpus[1].output = nil end end) == nil)
    --slow calculation, plain case
    assert(run(function(w) w.computingUntil = 100 end) == "main")
    --slow calculation: a CPU that was busy took the job while another player's identical one started
    assert(run(function(w)
        w.computingUntil, w.takes = 100, 3
        w.onStart = function(s) w.addCpu("stranger", s) end
    end) == nil)
end)

test("out of time: later commands are not started and not reported", function()
    local w = standard()
    w.computingUntil = 1e9
    local step = boot(w)
    local commands = {request(70).commands[1], request(71).commands[1], cancel(72, "main").commands[1]}
    step({commands=commands})
    local post = step({commands=commands})
    expect(post, 70, "starting")
    assert(not result(post, 71) and not result(post, 72))
    --the second time round 70 is only repeated, so 71 gets its turn
    post = step({commands=commands})
    expect(post, 71, "starting")
    assert(not result(post, 72))
    expect(step(), 72, "rejected", "not crafting")
    assert(#w.requests == 2)
    local u = standard()
    u.computingUntil = 1e9
    local first = boot(u)
    first({commands=commands})
    first()
    local file = u.files["/home/craft_commands.done"]
    assert(file:find("70@", 1, true) and not file:find("71@", 1, true) and not file:find("72@", 1, true), file)
end)

--Stand-in for CraftingStatus in GTNH OpenComputers 1.12.71 (NetworkControl.scala), including what its
--save() and load() do to the live object.
local function scalaJob()
    local computing, link, failed, reason = true, nil, false, "no link"
    local job = {}
    job.status = {
        isComputing=function() return computing end,
        hasFailed=function() return failed, reason end,
        isCanceled=function()
            if computing then return false, "computing" end
            if link then return link.canceled end
            return failed, reason
        end,
        isDone=function()
            if computing then return false, "computing" end
            if link then return link.done end
            return not failed, reason
        end,
    }
    function job.setLink() computing, link = false, {canceled=false, done=false} job.link = link end
    function job.fail(r) computing, failed, reason = false, true, "request failed (" .. r .. ")" end
    function job.save() failed = not (link and link.done) end
    function job.load() computing, link = false, nil end
    return job
end

--A booted script with one request (id 80) whose status is the stand-in above; it is still calculating.
local function scalaRequest()
    local w, job = standard(), scalaJob()
    w.makeStatus = function() return job.status end
    local step = boot(w)
    step(request(80))
    local function start() job.setLink() w.cpus[1].output = PLATE end
    local function neverRejected()
        assert(not w.files["/home/craft_commands.done"]:find("\trejected", 1, true), w.files["/home/craft_commands.done"])
    end
    return w, job, step, start, neverRejected
end

test("world save while calculating: not rejected, then running, then ended", function()
    local _, job, step, start, neverRejected = scalaRequest()
    job.save()
    assert(job.status.hasFailed() == true)
    expect(step(), 80, "starting")
    start()
    assert(expect(step(), 80, "running").cpu_name == "main")
    job.save()
    step({acked={80}})
    job.link.done = true
    expect(step(), 80, "ended", "craft finished")
    neverRejected()
end)

test("world save while running: stays running, then ended", function()
    local _, job, step, start, neverRejected = scalaRequest()
    start()
    expect(step(), 80, "running")
    step({acked={80}})
    job.save()
    assert(not result(step(), 80) and not result(step(), 80))
    job.link.done = true
    expect(step(), 80, "ended", "craft finished")
    neverRejected()
end)

test("genuine failure: rejected with the game's text, with or without a world save first", function()
    for _, saved in ipairs({false, true}) do
        local _, job, step = scalaRequest()
        if saved then job.save() end
        job.fail("missing resources?")
        expect(step(), 80, "rejected", "request failed (missing resources?)")
    end
end)

test("world save while running, then cancelled in-game: ended, cancelled", function()
    local w, job, step, start, neverRejected = scalaRequest()
    start()
    expect(step(), 80, "running")
    job.save()
    job.link.canceled = true
    w.cpus[1].output = nil
    expect(step(), 80, "ended", "cancelled")
    neverRejected()
end)

test("link lost by a reload: ended, may still be running, not rejected", function()
    for _, running in ipairs({false, true}) do
        local _, job, step, start, neverRejected = scalaRequest()
        if running then
            start()
            expect(step(), 80, "running")
        end
        job.save()
        job.load()
        expect(step(), 80, "ended", "may still be running")
        neverRejected()
    end
end)

for _, t in ipairs(tests) do
    local ok, err = pcall(t[2])
    print((ok and "ok    " or "FAIL  ") .. t[1])
    if not ok then failures = failures + 1 print("      " .. tostring(err)) end
end
print(string.format("%d tests, %d failed", #tests, failures))
os.exit(failures == 0 and 0 or 1)
