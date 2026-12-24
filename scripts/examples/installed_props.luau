--!strict
-- Installed Props: your add-on props as a list in vise-menu (GTA VI 1.0.2.1).
--
-- VISE Menu -> Extensions & Custom Menus -> Installed Props. Enter on a prop puts it
-- in front of you. The list is scripts/lib/installed_props_list.luau, written by
-- scripts/stream-prop/import_prop.py on every import (or by installed_props.py for
-- props you copied in yourself). New props need a restart of the game.
--
-- Install: copy this file into scripts/, beside the runner's scripts/lib.

local MenuBridge = require("menu_bridge")

local LANGUAGE = "en" -- "en" or "pt"

local WORDS: { [string]: { [string]: string } } = {
    en = {
        title = "Installed Props",
        about = "Add-on props in mods/stream. Enter puts one in front of you.",
        page = "Installed Props, page %d",
        frozen = "Freeze In Place",
        frozen_about = "On: the next prop stays where it is put. Off: it can be pushed and falls.",
        last = "Delete Last Prop",
        all = "Delete All Props From This List",
        size = "%.2f x %.2f x %.2f m (wide, deep, high)",
        empty = "No props listed: import one first",
        ready = "%d prop(s) listed",
        unknown = "the game does not know %s: restart it after an import",
        busy = "still waiting for %s",
        placed = "placed %s",
        missing = "%s did not appear",
        deleted = "deleted %d prop(s)",
        cut = "%d prop(s) do not fit the menu and are left out",
    },
    pt = {
        title = "Props Instalados",
        about = "Props adicionados em mods/stream. Enter cria um na sua frente.",
        page = "Props Instalados, página %d",
        frozen = "Prender no Lugar",
        frozen_about = "Ligado: o próximo prop fica parado onde foi criado. Desligado: ele cai e pode ser empurrado.",
        last = "Apagar o Último",
        all = "Apagar Todos Desta Lista",
        size = "%.2f x %.2f x %.2f m (largura, fundo, altura)",
        empty = "Nenhum prop na lista: importe um primeiro",
        ready = "%d prop(s) na lista",
        unknown = "o jogo não conhece %s: reinicie depois de importar",
        busy = "ainda esperando %s",
        placed = "criado: %s",
        missing = "%s não apareceu",
        deleted = "%d prop(s) apagado(s)",
        cut = "%d prop(s) não cabem no menu e ficaram de fora",
    },
}
local W = WORDS[LANGUAGE] or WORDS.en

local PER_PAGE = 50
local MAX_LISTED = 150 -- all scripts share 32 KiB of menu
local GAP = 1.5 -- metres between you and the nearest side of a prop
local WAIT_S = 20

type Prop = { any } -- name, width, depth, height
type Order = { name: string, hash: any, at: { number }, reach: number, turn: number, t: number, asked: boolean, frozen: boolean }

-- not there before the first import
local found, listed = pcall(require, "installed_props_list") -- vise-validate: ignore
local props: { Prop } = if found and type(listed) == "table" then listed :: any else {}

local order: Order? = nil
local late: { Order } = {} -- deleted before they appeared
local placed: { { h: string, name: string, at: { number } } } = {}
local todo: { () -> () } = {} -- menu clicks, run on the tick
local frozen = true
local clock = 0

local function say(text: string)
    vise.log("installed_props: " .. text)
end

local function call(name: string, sig: string, ...: any): (boolean, any, any, any)
    local ok, a, b, c = pcall(vise.native.call, name, sig, ...)
    if not ok then
        say(name .. ": " .. tostring(a))
    end
    return ok, a, b, c
end

local function exists(h: any): boolean
    if type(h) ~= "string" or not vise.native.handle_valid(h) then
        return false
    end
    local ok, yes = call("ENTITY::DOES_ENTITY_EXIST", "h->b", h)
    return ok and yes == true
end

local function delete(h: string): boolean
    if not exists(h) then
        return false
    end
    call("OBJECT::DELETE_OBJECT", "buf->", buffer.fromstring(h))
    return true
end

-- VISE::_CREATE_OBJECT returns no handle: the object is found by its model and place.
local function find(o: Order): string?
    for _, mission in { true, false } do
        local ok, h = call("OBJECT::GET_CLOSEST_OBJECT_OF_TYPE", "v3,f32,u64,u64,b->h", o.at[1], o.at[2], o.at[3], o.reach, o.hash, 0, mission)
        if ok and exists(h) then
            local known = false
            for _, p in placed do
                known = known or p.h == h
            end
            if not known then
                return h
            end
        end
    end
    return nil
end

-- True when a prop of this model stands so near that it would be taken for the new one.
local function taken(name: string, x: number, y: number, z: number, reach: number): boolean
    for _, p in placed do
        local dx, dy, dz = p.at[1] - x, p.at[2] - y, p.at[3] - z
        if p.name == name and dx * dx + dy * dy + dz * dz < 4 * reach * reach and exists(p.h) then
            return true
        end
    end
    return false
end

local function place(prop: Prop)
    local name, wide, deep, high = prop[1], prop[2], prop[3], prop[4]
    if order then
        say(string.format(W.busy, order.name))
        return
    end
    local _, ped = call("PLAYER::PLAYER_PED_ID", "->h")
    if not exists(ped) then
        return
    end
    local hash = vise.mm3_64(name)
    local _, valid = call("STREAMING::IS_MODEL_VALID", "u64->b", hash)
    if valid ~= true then
        say(string.format(W.unknown, name))
        return
    end
    local reach = 0.5 + high
    local ahead = GAP + deep / 2
    for step = 0, 20 do
        local ok, x, y, z = call("ENTITY::GET_OFFSET_FROM_ENTITY_IN_WORLD_COORDS", "h,v3->v3", ped, step * (2 * reach + wide), ahead, 0)
        if not ok then
            return
        end
        if not taken(name, x, y, z, reach) then
            local _, turn = call("ENTITY::GET_ENTITY_HEADING", "h->f32", ped)
            order = { name = name, hash = hash, at = { x, y, z }, reach = reach, turn = turn or 0, t = clock, asked = false,
                frozen = frozen }
            return
        end
    end
end

local function delete_last()
    if order then
        if order.asked then
            table.insert(late, order)
        end
        order = nil
        return
    end
    while #placed > 0 do
        local p = table.remove(placed) :: any
        if delete(p.h) then
            say(string.format(W.deleted, 1))
            return
        end
    end
end

local function delete_all()
    if order and order.asked then
        table.insert(late, order)
    end
    order = nil
    local n = 0
    for _, p in placed do
        n += if delete(p.h) then 1 else 0
    end
    placed = {}
    say(string.format(W.deleted, n))
end

local function follow(o: Order)
    if not o.asked then
        local ok, queued = call("VISE::_CREATE_OBJECT", "u64,v3,b->i32", o.hash, o.at[1], o.at[2], o.at[3], false)
        if not ok then
            order = nil
        elseif queued ~= 0 then -- 0: the queue is full, ask again
            o.asked, o.t = true, clock
        elseif clock - o.t > WAIT_S then
            say(string.format(W.missing, o.name))
            order = nil
        end
        return
    end
    local h = find(o)
    if h then
        order = nil
        table.insert(placed, { h = h, name = o.name, at = o.at })
        call("ENTITY::SET_ENTITY_HEADING", "h,f32->", h, o.turn)
        call("OBJECT::PLACE_OBJECT_ON_GROUND_PROPERLY", "h,b,b->b", h, false, false)
        call("ENTITY::FREEZE_ENTITY_POSITION", "h,b->", h, o.frozen)
        if not o.frozen then
            call("ENTITY::SET_ENTITY_DYNAMIC", "h,b->", h, true)
            call("PHYSICS::ACTIVATE_PHYSICS", "h->", h)
        end
        say(string.format(W.placed, o.name))
    elseif clock - o.t > WAIT_S then
        say(string.format(W.missing, o.name))
        table.insert(late, o)
        order = nil
    end
end

local bridge: any = MenuBridge.new()
local count = math.min(#props, MAX_LISTED)
local main: any = bridge:add_menu("installed_props", W.title, W.about)
main:add_toggle("frozen", W.frozen, W.frozen_about, frozen, function(on: boolean)
    frozen = on
end)
main:add_action("delete_last", W.last, "", function()
    table.insert(todo, delete_last)
end)
main:add_action("delete_all", W.all, "", function()
    table.insert(todo, delete_all)
end)
if count == 0 then
    main:add_action("empty", W.empty, "")
end
local page = main
for i = 1, count do
    if i > 1 and (i - 1) % PER_PAGE == 0 then
        local n = (i - 1) // PER_PAGE + 1
        page = bridge:add_menu("installed_props_" .. n, string.format(W.page, n), W.about)
    end
    local prop = props[i]
    page:add_action("p" .. i, prop[1], string.format(W.size, prop[2], prop[3], prop[4]), function()
        table.insert(todo, function()
            place(prop)
        end)
    end)
end
if #props > count then
    say(string.format(W.cut, #props - count))
end
if not bridge:sync(true) then
    say("the menu did not take the list")
end

vise.on_tick(function(dt: number)
    clock += dt
    bridge:poll()
    if not vise.native.available() then
        todo = {}
        return
    end
    local now = todo
    todo = {}
    for _, run in now do
        run()
    end
    if order then
        follow(order)
    end
    for i = #late, 1, -1 do
        local h = find(late[i])
        if h then
            delete(h)
        end
        if h or clock - late[i].t > 60 then
            table.remove(late, i)
        end
    end
end)

vise.on_unload(function()
    delete_all()
end)

say(string.format(W.ready, #props))
