-- Small deterministic engine doubles. No game files or network required.
Events = {}
for _,k in ipairs({"OnTick","OnZombieDead","OnFillContainer","OnClientCommand","OnServerCommand"}) do
    local name=k
    Events[k]={Add=function(f) _G[name]=f end}
end
function tick() for i=1,15 do OnTick() end end
function isServer() return server end
function isClient() return client end
replies = {}
function sendServerCommand(p,m,k,args) replies[p]=args end
function sendClientCommand(m,k,args) request=args end
function ZombRand(n) return 0 end
function require() end
function instanceof(obj,name) return name=="IsoObject" or name=="ItemContainer" end
function instanceItem() return {addPage=function(self,i,body) self.body=body end} end
LootMaps={Init={}}
StashUtil={newStash=function(id) stash={id=id,addStamp=function() end} return stash end}
saved={}
ModData={getOrCreate=function() return saved end}
hearing=3
function getSandboxOptions()
    return {getOptionByName=function() return {getValue=function() return hearing end} end,
            set=function(self,k,v) hearing=v end}
end
sq={x=21102,level=-1}
function sq:getX() return self.x end
function sq:getY() return 402 end
function sq:getZ() return self.level end
function sq:getRoom() return {} end
items={}
c={getParent=function() return {getSquare=function() return sq end} end}
function c:getItems() return {size=function() return #items end} end
function c:AddItem(item) table.insert(items,item) return item end
z={data={},hp=1}
function z:getInventory() return c end
function z:getOnlineID() return 7 end
function z:getSquare() return sq end
function z:getX() return sq.x end
function z:getY() return sq:getY() end
function z:getVariableBoolean() return false end
function z:isCrawling() return false end
function z:getModData() return self.data end
function z:getHealth() return self.hp end
function z:setHealth(h) self.hp=h end
function z:DoZombieStats() self.heard=hearing end
function z:doSprinter() self.fast=(self.fast or 0)+1 end
function getCell()
    return {getZombieList=function() return {size=function() return 1 end,get=function() return z end} end}
end
