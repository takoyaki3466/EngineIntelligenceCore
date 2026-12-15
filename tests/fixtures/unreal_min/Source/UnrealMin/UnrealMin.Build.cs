using UnrealBuildTool;

public class UnrealMin : ModuleRules
{
	public UnrealMin(ReadOnlyTargetRules Target) : base(Target)
	{
		PublicDependencyModuleNames.AddRange(new string[] { "Core", "CoreUObject", "Engine" });
	}
}
