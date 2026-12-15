--!strict
-- EIC Roblox Studio plugin: sends the place's instance tree, attributes and a guess at
-- RemoteEvent wiring to `eic inbox-serve` (http://127.0.0.1:7781), and Studio output errors
-- to its /errors endpoint. Studio plugins cannot write files, hence the local HTTP hop.
--
-- Install: copy this file to the Studio Plugins folder (Plugins > Plugins Folder), then run
-- `eic inbox-serve` in the project. Studio has no "saved" event for plugins: the export
-- runs from the toolbar button, a few seconds after edits settle, and when the place closes.
-- Instances that Rojo files already define are owned by those files on the EIC side.

local HttpService = game:GetService("HttpService")
local ChangeHistoryService = game:GetService("ChangeHistoryService")
local LogService = game:GetService("LogService")
local RunService = game:GetService("RunService")

local ENDPOINT = "http://127.0.0.1:7781"
local SERVICES = {
	"Workspace",
	"ReplicatedStorage",
	"ReplicatedFirst",
	"ServerScriptService",
	"ServerStorage",
	"StarterGui",
	"StarterPack",
	"StarterPlayer",
	"Lighting",
	"SoundService",
	"Teams",
}
local SIGNAL_CLASSES = {
	RemoteEvent = true,
	UnreliableRemoteEvent = true,
	RemoteFunction = true,
	BindableEvent = true,
	BindableFunction = true,
}
local SCRIPT_CLASSES = { Script = true, LocalScript = true, ModuleScript = true }
local MAX_NODES = 20000
local DEBOUNCE = 5

if RunService:IsRunning() then
	return -- not inside play-test sessions
end

local function pathOf(inst: Instance): string
	local parts = {}
	local cur: Instance? = inst
	while cur and cur ~= game do
		table.insert(parts, 1, cur.Name)
		cur = cur.Parent
	end
	return table.concat(parts, "/")
end

local function uriOf(inst: Instance): string
	return "roblox://place/game::" .. pathOf(inst)
end

local function valueText(v: any): string
	local t = typeof(v)
	if t == "string" then
		return v
	elseif t == "number" or t == "boolean" then
		return tostring(v)
	end
	return t .. "(" .. tostring(v) .. ")"
end

local function post(route: string, body: any): boolean
	local ok, err = pcall(function()
		HttpService:PostAsync(
			ENDPOINT .. route,
			HttpService:JSONEncode(body),
			Enum.HttpContentType.ApplicationJson,
			false
		)
	end)
	if not ok then
		warn("[EIC] cannot reach eic inbox-serve: " .. tostring(err))
	end
	return ok
end

-- One record per service: nodes, CONTAINS edges, attributes and a few value props.
local function exportService(service: Instance, remotes: { Instance }, scripts: { Instance }): any
	local nodes, edges, props = {}, {}, {}
	local count = 0
	local seen: { [string]: boolean } = {}
	local function visit(inst: Instance)
		local uri = uriOf(inst)
		if count >= MAX_NODES or seen[uri] then
			return -- over the cap, or a same-named sibling (paths are built from names)
		end
		count += 1
		seen[uri] = true
		local kind = if SIGNAL_CLASSES[inst.ClassName] then "signal" else "scene_node"
		table.insert(nodes, {
			kind = kind,
			uri = uri,
			name = inst.Name,
			attrs = { path = pathOf(inst), class_name = inst.ClassName, studio = true },
		})
		for key, value in inst:GetAttributes() do
			table.insert(props, { node_uri = uri, key = "attr:" .. key, value = valueText(value) })
		end
		if inst:IsA("ValueBase") then
			local ok, v = pcall(function()
				return (inst :: any).Value
			end)
			if ok then
				table.insert(props, { node_uri = uri, key = "Value", value = valueText(v) })
			end
		end
		if SIGNAL_CLASSES[inst.ClassName] then
			table.insert(remotes, inst)
		elseif SCRIPT_CLASSES[inst.ClassName] then
			table.insert(scripts, inst)
		end
		for _, child in inst:GetChildren() do
			if count >= MAX_NODES or seen[uriOf(child)] then
				continue
			end
			table.insert(edges, {
				src_uri = uri,
				rel = "CONTAINS",
				target = { uri = uriOf(child) },
				evidence = "studio hierarchy",
				confidence = "confirmed",
			})
			visit(child)
		end
	end
	visit(service)
	return {
		unit = "studio/" .. service.Name,
		content_hash = "",
		deleted = false,
		nodes = nodes,
		edges = edges,
		props = props,
	}
end

-- A remote whose name appears in a script next to :Connect / :Fire* is "wired" (a guess:
-- the EIC adapter's Luau analysis of Rojo files is the precise source).
local function wiring(remotes: { Instance }, scripts: { Instance }): { any }
	local edges = {}
	for _, s in scripts do
		local ok, source = pcall(function()
			return (s :: any).Source
		end)
		if ok and type(source) == "string" then
			for _, r in remotes do
				local name = r.Name
				if string.find(source, name, 1, true) then
					local listens = string.find(source, ":Connect", 1, true) ~= nil
					local fires = string.find(source, ":Fire", 1, true) ~= nil
						or string.find(source, ":Invoke", 1, true) ~= nil
					if listens or fires then
						table.insert(edges, {
							src_uri = uriOf(s),
							rel = "BINDS_EVENT",
							target = { uri = uriOf(r) },
							evidence = "studio: " .. s.Name .. " mentions " .. name,
							confidence = "guess",
							attrs = { mode = if listens then "listen" else "fire" },
						})
					end
				end
			end
		end
	end
	return edges
end

local function exportAll()
	local records = {}
	local remotes = {}
	local scriptsOf: { [any]: { Instance } } = {}
	for _, name in SERVICES do
		local ok, service = pcall(function()
			return game:GetService(name)
		end)
		if ok and service then
			local scripts = {}
			local record = exportService(service, remotes, scripts)
			table.insert(records, record)
			scriptsOf[record] = scripts
		end
	end
	-- wiring edges go into the record that holds the script (an edge starts from a node of
	-- its own record; scripts that Rojo files define are dropped there, and so are their
	-- guesses, since the adapter reads those files precisely)
	for _, record in records do
		for _, e in wiring(remotes, scriptsOf[record]) do
			table.insert(record.edges, e)
		end
	end
	if post("/delta", records) then
		print(string.format("[EIC] exported %d services to eic inbox-serve", #records))
	end
end

-- Output errors -> /errors (batched).
local pendingErrors = {}
local flushScheduled = false
local function flushErrors()
	flushScheduled = false
	if #pendingErrors == 0 then
		return
	end
	local batch = pendingErrors
	pendingErrors = {}
	post("/errors", batch)
end

LogService.MessageOut:Connect(function(message: string, kind: Enum.MessageType)
	if kind ~= Enum.MessageType.MessageError then
		return
	end
	if string.find(message, "[EIC]", 1, true) then
		return
	end
	table.insert(pendingErrors, { kind = "runtime", message = message, stack = "" })
	if not flushScheduled then
		flushScheduled = true
		task.delay(2, flushErrors)
	end
end)

-- Debounced export after edits settle.
local generation = 0
local function scheduleExport()
	generation += 1
	local mine = generation
	task.delay(DEBOUNCE, function()
		if mine == generation then
			exportAll()
		end
	end)
end

ChangeHistoryService.OnUndo:Connect(scheduleExport)
ChangeHistoryService.OnRedo:Connect(scheduleExport)
pcall(function()
	(ChangeHistoryService :: any).OnRecordingFinished:Connect(scheduleExport)
end)

local toolbar = plugin:CreateToolbar("EIC")
local button = toolbar:CreateButton("Export", "Send the place to eic inbox-serve", "")
button.ClickableWhenViewportHidden = true
button.Click:Connect(exportAll)

plugin.Unloading:Connect(function()
	flushErrors()
end)
