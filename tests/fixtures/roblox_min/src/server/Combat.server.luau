local ReplicatedStorage = game:GetService("ReplicatedStorage")
local Util = require(ReplicatedStorage.Shared.Util)
local Remotes = ReplicatedStorage.Remotes

local Combat = {}

function Combat.ApplyDamage(humanoid, amount)
	local dealt = Util.clamp(amount, 0, 100)
	humanoid.Health -= dealt
	return dealt
end

local function onDamage(player, amount)
	Combat.ApplyDamage(player.Character.Humanoid, amount)
end

Remotes.DamageEvent.OnServerEvent:Connect(onDamage)

return Combat
