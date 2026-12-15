local ReplicatedStorage = game:GetService("ReplicatedStorage")
local Flash = require(script.Parent.Effects.Flash)

local damage = ReplicatedStorage:WaitForChild("Remotes"):WaitForChild("DamageEvent")

local function onHit(amount)
	Flash.play()
	damage:FireServer(amount)
end

local heal = ReplicatedStorage:FindFirstChild("Heal" .. "Event")
return onHit
