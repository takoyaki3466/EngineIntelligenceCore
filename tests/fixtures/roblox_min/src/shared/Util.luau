local Util = {}

function Util.clamp(value, low, high)
	if value < low then
		return low
	end
	return math.min(value, high)
end

return Util
