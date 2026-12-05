local component = require("component")
local internet = require("internet")
local json = require("json")
local os = require("os")
 

--Setting up configurations
local API_ENDPOINT = "https://gtnh-status-checker.onrender.com/update-crafts"
--The key lives in its own file on this computer so it never ends up in the script (or in git).
local API_KEY_FILE = "/home/craft_api.key"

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
local function sendPayload(payload)
    local body = ""
    for chunk in internet.request(API_ENDPOINT, payload, HEADER, "POST") do
        body = body .. chunk
    end
    return body
end

--Setting up the function
local function getCpuCrafts()
    local cpus = component.me_interface.getCpus()
    local data = {}
    for _, cpu in ipairs(cpus) do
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
                ["pendingItems"]=pendingItems
            }
        )
    end
    
    return data
end
 
 
local function dataSerializer(data)
    --Checking if data is a table first
    assert(type(data) == "table", "data must be a table")
 
    local payload = json.encode(data)
    
    return payload
end
 
 
--Main script
while true do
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
 
    os.sleep(60)
end