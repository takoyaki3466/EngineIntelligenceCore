using UnrealBuildTool;

public class EicExporter : ModuleRules
{
	public EicExporter(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsageMode = PCHUsageMode.UseExplicitOrSharedPCHs;
		PublicDependencyModuleNames.AddRange(new string[] { "Core", "CoreUObject", "Engine" });
		PrivateDependencyModuleNames.AddRange(new string[]
		{
			"UnrealEd", "BlueprintGraph", "Kismet", "AssetRegistry", "Json", "Projects"
		});
	}
}
