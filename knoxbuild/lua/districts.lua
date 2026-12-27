-- The packager prepends module, cfg, roomGroups and the world bounds.
local buckets, notes = {}, {}
local function bucket(x,y)
    return math.floor(x / 64) .. ":" .. math.floor(y / 64)
end

local function add(s)
    if s.note then table.insert(notes, s) end
    local x1,y1 = s.x-s.radius,s.y-s.radius
    local x2,y2 = s.x+s.w+s.radius,s.y+s.h+s.radius
    for _,floor in pairs(s.floors) do
        for _,box in ipairs(floor[2]) do
            x1,y1 = math.min(x1,s.x+box[1]),math.min(y1,s.y+box[2])
            x2,y2 = math.max(x2,s.x+box[1]+box[3]),math.max(y2,s.y+box[2]+box[4])
        end
    end
    for i=math.floor(x1/64),math.floor(x2/64) do
        for j=math.floor(y1/64),math.floor(y2/64) do
            local k = bucket(i*64,j*64)
            buckets[k] = buckets[k] or {}
            table.insert(buckets[k],s)
        end
    end
end

local function stash(id,x,y)
    require "StashDescriptions/StashUtil"
    local desc = StashUtil.newStash(id,"Map","Base.RosewoodMap","Stash_AnnotedMap")
    desc.buildingX,desc.buildingY = x,y
    desc.spawnTable = "ToolsCache1"
    desc:addStamp("Circle",nil,x,y,0.65,0.054,0.054)
end

-- GENERATED SITES

local function inside(x,y)
    return x >= left and y >= top and x < left+width and y < top+height
end

local function lookup(sq)
    local x,y,z = sq:getX(),sq:getY(),sq:getZ()
    if not inside(x,y) then return nil end
    local risk = 0
    local nearby = buckets[bucket(x,y)]
    if not nearby then return risk end
    local indoors = sq:getRoom()
    for _,s in ipairs(nearby) do
        local floor = s.floors[z]
        local u,v = x-s.x,y-s.y
        if indoors and floor then
            for _,b in ipairs(floor[2]) do
                if u>=b[1] and u<b[1]+b[3] and v>=b[2] and v<b[2]+b[4] then
                    if z==0 and floor[1]>=60 and indoors.getName
                        and not roomGroups[indoors:getName()] then
                        return math.floor(floor[1]*0.64),s
                    end
                    return floor[1],s
                end
            end
        end
        if z == 0 then
            local dx,dy = math.max(0,math.max(-u,u-s.w)),math.max(0,math.max(-v,v-s.h))
            local f = 1-math.sqrt(dx*dx+dy*dy)/s.radius
            if f>0 then risk = math.max(risk,s.peak*f*f) end
        end
    end
    return risk
end

local function npc(z,d)
    if d.ProjectALifeOwned or d.ProjectALifeActor or d.ProjectALifeUID or d.ProjectALifeCorpseOf
        or z:getVariableBoolean("ALifeActor") then return true end
    local api = ProjectALife and ProjectALife.Interop
    return api and api.isNpc and api.isNpc(z)
end

local function roll(p,risk)
    return p>0 and risk>0 and ZombRand(10000)<p*risk
end

-- Server owns all rolls, health and drops. Do not recalculate on stairs,
-- loading an existing actor, or handing AI ownership to another player.
local function assign(z)
    local data = z:getModData()
    if npc(z,data) then return nil end
    if data[module] then return data[module] end
    local sq = z:getSquare()
    if not sq then return nil end
    local risk = lookup(sq)
    if risk == nil then return nil end
    local state = {risk=risk, speed=roll(cfg.speed,risk), hearing=roll(cfg.hearing,risk)}
    data[module] = state
    if roll(cfg.toughness,risk) and z:getHealth()>0 then
        z:setHealth(z:getHealth()*1.5)
    end
    return state
end

-- B42 exposes doSprinter directly. Pinpoint hearing is sampled by DoZombieStats.
-- Only sample on a local AI client or single-player, never on a dedicated server.
-- No yield, save or broadcast inside the guarded sampling interval.
local function hear(z)
    local opts = getSandboxOptions()
    local key = "ZombieLore.Hearing"
    local option = opts:getOptionByName(key)
    if not option then return end
    local old = option:getValue()
    if old == nil or old == 1 then return end
    local hp = z:getHealth()
    local ok = pcall(function()
        opts:set(key,1)
        z:DoZombieStats()
    end)
    opts:set(key,old)
    if z:getHealth() ~= hp then z:setHealth(hp) end
    if not ok then print(module .. " could not apply hearing") end
end

local function apply(z,state)
    if state.hearing then hear(z) end
    if state.speed and not z:isCrawling() then z:doSprinter() end
end

local function scan(fn)
    local cell = getCell()
    local list = cell and cell:getZombieList()
    if not list then return end
    for i=0,list:size()-1 do
        local z = list:get(i)
        if z and z:getHealth()>0 then fn(z) end
    end
end

local function sync()
    -- Send compact traits only. Clients cannot nominate a risk or award loot.
    local pending,waiting = {},false
    local ticks = 0
    if isServer() then
        Events.OnClientCommand.Add(function(mod,cmd,player,args)
            if mod == module and cmd == "traits" and player and args then
                pending[player] = args
                waiting = true
            end
        end)
    elseif isClient() then
        Events.OnServerCommand.Add(function(mod,cmd,args)
            if mod ~= module or cmd ~= "traits" or not args then return end
            scan(function(z)
                local d = z:getModData()
                local flags = args[tostring(z:getOnlineID())]
                if flags and not d[module] and not npc(z,d) then
                    d[module] = true
                    if flags>0 then apply(z,{speed=flags%2==1,hearing=flags>=2}) end
                end
            end)
        end)
    end

    Events.OnTick.Add(function()
        ticks = ticks+1
        if ticks < 15 then return end
        ticks = 0
        if isClient() then
            local ask,count = {},0
            scan(function(z)
                local id,d = z:getOnlineID(),z:getModData()
                if id>=0 and count<128 and not d[module] and not npc(z,d)
                    and inside(z:getX(),z:getY()) then
                    ask[tostring(id)] = true
                    count = count+1
                end
            end)
            if count>0 then sendClientCommand(module,"traits",ask) end
        elseif isServer() then
            local replies = {}
            scan(function(z)
                local state = assign(z)
                if state and waiting then
                    local id = tostring(z:getOnlineID())
                    for player,ask in pairs(pending) do
                        if ask[id] then
                            replies[player] = replies[player] or {}
                            replies[player][id] = (state.speed and 1 or 0)+(state.hearing and 2 or 0)
                        end
                    end
                end
            end)
            pending,waiting = {},false
            for player,args in pairs(replies) do sendServerCommand(player,module,"traits",args) end
        else
            scan(function(z)
                if not z:getModData()[module] then
                    local state = assign(z)
                    if state then apply(z,state) end
                end
            end)
        end
    end)
end

local traits = cfg.speed+cfg.hearing>0
if traits or (not isClient() and cfg.toughness+cfg.corpses>0) then sync() end
if isClient() then return end

if cfg.corpses>0 then
    Events.OnZombieDead.Add(function(z)
        local state = assign(z)
        if not state or state.dead then return end
        state.dead = true
        if roll(cfg.corpses,state.risk) then
            local items = {"Base.Bandage","Base.Battery","Base.Lighter"}
            z:getInventory():AddItem(items[1+ZombRand(#items)])
        end
    end)
end

-- Reserve one shared slot per generated award. Even after loot respawn,
-- no inventory is cleared, no object is moved and no reward is repeated.
local rewards = {arms="Base.556Box",medical="Base.Antibiotics",tools="Base.DuctTape",
                 food="Base.CannedCorn",general="Base.Battery"}
local suitable = {crate=true,metal_shelves=true,shelves=true,locker=true,
                  counter=true,metalbox=true,gunlocker=true,filingcabinet=true,
                  desk=true,medicine=true,gunstore=true,wardrobe=true,displaycase=true,
                  militarycrate=true,militarylocker=true,shelvesmag=true,smallbox=true,
                  grocerstand=true,fridge=true,overhead=true}
local function fill(room,kind,container)
    if not suitable[kind] or not container or not instanceof(container,"ItemContainer") then return end
    local parent = container:getParent()
    if not parent or not instanceof(parent,"IsoObject") or instanceof(parent,"IsoDeadBody")
        or instanceof(parent,"BaseVehicle") then return end
    local sq = parent:getSquare()
    if not sq or not sq:getRoom() then return end
    local _,s = lookup(sq)
    if not s then return end
    local saved = ModData.getOrCreate(module)
    for i,a in ipairs(s.awards) do
        local key = s.id .. "/" .. i
        if not saved[key] and a[1]==sq:getZ() and roomGroups[room]==a[2] then
            -- Ordinary bonuses follow the base roll. An empty vanilla shelf
            -- stays empty. The physical note's stockpile is independently reserved.
            if (i==1 and s.note) or container:getItems():size()>0 then
                if container:AddItem(rewards[a[2]]) then saved[key] = true end
            end
            return
        end
    end
    -- A physical sheet points to an existing stockpile in a different building.
    -- Reading it neither unlocks nor creates inventory.
    local index = saved.nextNote or 1
    local target = notes[index]
    if target and target ~= s and (kind=="desk" or kind=="filingcabinet" or kind=="counter")
        and ZombRand(100)<4 then
        local sheet = instanceItem("Base.SheetPaper2")
        if not sheet or not sheet.addPage then return end
        local ax,ay = target.note[1],target.note[2]
        local dx,dy = ax-sq:getX(),ay-sq:getY()
        local ns = dy<0 and "N" or "S"
        local ew = dx<0 and "W" or "E"
        local bearing = math.abs(dx)*2<math.abs(dy) and ns
            or (math.abs(dy)*2<math.abs(dx) and ew or ns..ew)
        local distance = math.floor(math.sqrt(dx*dx+dy*dy))
        sheet:addPage(1,bearing .. " ~" .. distance .. "m  /  X " .. ax .. "   Y " .. ay
            .. "   Z " .. target.awards[1][1])
        if container:AddItem(sheet) then saved.nextNote = index+1 end
    end
end
if cfg.loot>0 or #notes>0 then Events.OnFillContainer.Add(fill) end
