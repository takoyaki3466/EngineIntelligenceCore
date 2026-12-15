// EIC exporter: turns a saved Blueprint or level package into one GraphDelta line for
// <Project>/.eic/inbox/*.jsonl (the format of SPEC_P2-P6 "inbox"). Editor only.
#pragma once

#include "CoreMinimal.h"
#include "Commandlets/Commandlet.h"
#include "Modules/ModuleInterface.h"
#include "UObject/ObjectSaveContext.h"
#include "EicExport.generated.h"

class UPackage;
struct FAssetData;
class FJsonObject;

namespace EicExport
{
	/** One inbox record for the package, or nullptr when it holds nothing to export. */
	TSharedPtr<FJsonObject> BuildRecord(UPackage* Package);

	/** A "deleted": true record for a removed or renamed-away package. */
	TSharedPtr<FJsonObject> DeletedRecord(const FString& PackageName, bool bMap);

	/** Write records as a new file in .eic/inbox (temporary name, then rename). */
	bool WriteRecords(const TArray<TSharedPtr<FJsonObject>>& Records);
}

class FEicExporterModule : public IModuleInterface
{
public:
	virtual void StartupModule() override;
	virtual void ShutdownModule() override;

private:
	void OnPackageSaved(const FString& PackageFileName, UPackage* Package, FObjectPostSaveContext Context);
	void OnAssetRemoved(const FAssetData& Asset);
	void OnAssetRenamed(const FAssetData& Asset, const FString& OldObjectPath);
	FDelegateHandle SavedHandle;
	FDelegateHandle RemovedHandle;
	FDelegateHandle RenamedHandle;
};

/** UnrealEditor-Cmd <Project>.uproject -run=EicExport [-path=/Game] : export every
 *  Blueprint and level under the path (the full snapshot after a fresh checkout). */
UCLASS()
class UEicExportCommandlet : public UCommandlet
{
	GENERATED_BODY()

public:
	UEicExportCommandlet();
	virtual int32 Main(const FString& Params) override;
};
