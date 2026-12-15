#include "EicExport.h"

#include "AssetRegistry/AssetRegistryModule.h"
#include "AssetRegistry/IAssetRegistry.h"
#include "EdGraph/EdGraph.h"
#include "EdGraph/EdGraphNode.h"
#include "Engine/Blueprint.h"
#include "Engine/Level.h"
#include "Engine/World.h"
#include "GameFramework/Actor.h"
#include "HAL/FileManager.h"
#include "K2Node_CallFunction.h"
#include "K2Node_Event.h"
#include "Misc/DateTime.h"
#include "Misc/FileHelper.h"
#include "Misc/PackageName.h"
#include "Misc/SecureHash.h"
#include "Misc/Paths.h"
#include "Modules/ModuleManager.h"
#include "Policies/CondensedJsonPrintPolicy.h"
#include "Serialization/JsonSerializer.h"
#include "Serialization/JsonWriter.h"
#include "SourceCodeNavigation.h"
#include "UObject/Package.h"
#include "UObject/UnrealType.h"

IMPLEMENT_MODULE(FEicExporterModule, EicExporter)

DEFINE_LOG_CATEGORY_STATIC(LogEicExport, Log, All);

namespace
{
	// unreal://blueprint/Game/Blueprints/BP_X  (the adapter links Content/…/BP_X.uasset to it)
	FString BlueprintUri(const FString& PackageName)
	{
		return TEXT("unreal://blueprint/") + PackageName.RightChop(1);
	}

	FString LevelUri(const FString& PackageName)
	{
		return TEXT("unreal://level/") + PackageName.RightChop(1);
	}

	/** Content/Blueprints/BP_X.uasset (relative to the project directory, "/" separators). */
	FString UnitPath(UPackage* Package)
	{
		const FString PackageName = Package->GetName();
		const bool bMap = Package->ContainsMap();
		FString File;
		if (!FPackageName::TryConvertLongPackageNameToFilename(
				PackageName, File, bMap ? FPackageName::GetMapPackageExtension() : FPackageName::GetAssetPackageExtension()))
		{
			return FString();
		}
		File = FPaths::ConvertRelativePathToFull(File);
		FString Project = FPaths::ConvertRelativePathToFull(FPaths::ProjectDir());
		FPaths::NormalizeDirectoryName(Project);
		FPaths::NormalizeFilename(File);
		if (!FPaths::MakePathRelativeTo(File, *(Project + TEXT("/"))))
		{
			return FString();
		}
		return File;
	}

	TSharedPtr<FJsonObject> Node(const FString& Kind, const FString& Uri, const FString& Name)
	{
		TSharedPtr<FJsonObject> N = MakeShared<FJsonObject>();
		N->SetStringField(TEXT("kind"), Kind);
		N->SetStringField(TEXT("uri"), Uri);
		N->SetStringField(TEXT("name"), Name);
		N->SetObjectField(TEXT("attrs"), MakeShared<FJsonObject>());
		return N;
	}

	TSharedPtr<FJsonObject> Edge(
		const FString& Src, const FString& Rel, TSharedPtr<FJsonObject> Target, const FString& Evidence,
		const FString& Confidence)
	{
		TSharedPtr<FJsonObject> E = MakeShared<FJsonObject>();
		E->SetStringField(TEXT("src_uri"), Src);
		E->SetStringField(TEXT("rel"), Rel);
		E->SetObjectField(TEXT("target"), Target);
		E->SetStringField(TEXT("evidence"), Evidence);
		E->SetStringField(TEXT("confidence"), Confidence);
		return E;
	}

	TSharedPtr<FJsonObject> UriTarget(const FString& Uri)
	{
		TSharedPtr<FJsonObject> T = MakeShared<FJsonObject>();
		T->SetStringField(TEXT("uri"), Uri);
		return T;
	}

	/** Target of a call into C++: the header symbol when its file is in the project, else a
	 *  method name the EIC resolver matches. */
	TSharedPtr<FJsonObject> FunctionTarget(const UFunction* Function)
	{
		TSharedPtr<FJsonObject> T = MakeShared<FJsonObject>();
		const UClass* Owner = Function ? Function->GetOwnerClass() : nullptr;
		if (!Function || !Owner)
		{
			T->SetStringField(TEXT("expr"), TEXT("unknown function"));
			return T;
		}
		const FString ClassName = FString(Owner->GetPrefixCPP()) + Owner->GetName();
		FString Header;
		if (Owner->HasAnyClassFlags(CLASS_Native) && FSourceCodeNavigation::FindClassHeaderPath(Owner, Header))
		{
			Header = FPaths::ConvertRelativePathToFull(Header);
			FPaths::NormalizeFilename(Header);
			FString Project = FPaths::ConvertRelativePathToFull(FPaths::ProjectDir());
			if (FPaths::MakePathRelativeTo(Header, *Project) && !Header.StartsWith(TEXT("..")))
			{
				T->SetStringField(
					TEXT("uri"), FString::Printf(TEXT("unreal://code/%s::%s.%s"), *Header, *ClassName, *Function->GetName()));
				return T;
			}
		}
		T->SetStringField(TEXT("method"), Function->GetName());
		T->SetStringField(TEXT("receiver"), ClassName);
		return T;
	}

	void AddDependencies(
		const FString& PackageName, const FString& SrcUri, TArray<TSharedPtr<FJsonValue>>& Edges)
	{
		IAssetRegistry& Registry = FModuleManager::LoadModuleChecked<FAssetRegistryModule>("AssetRegistry").Get();
		TArray<FName> Deps;
		Registry.GetDependencies(FName(*PackageName), Deps);
		for (const FName& Dep : Deps)
		{
			const FString Path = Dep.ToString();
			if (!Path.StartsWith(TEXT("/Game/")))
			{
				continue; // engine and /Script/ packages are outside the project
			}
			TSharedPtr<FJsonObject> T = MakeShared<FJsonObject>();
			T->SetStringField(TEXT("game_path"), Path);
			Edges.Add(MakeShared<FJsonValueObject>(Edge(SrcUri, TEXT("REFS_ASSET"), T, TEXT("AssetRegistry dependency"), TEXT("confirmed"))));
		}
	}

	/** Properties whose value on the CDO differs from the parent class CDO. */
	void AddCdoOverrides(UBlueprint* Blueprint, const FString& Uri, TArray<TSharedPtr<FJsonValue>>& Props)
	{
		UClass* Generated = Blueprint->GeneratedClass;
		UClass* Parent = Generated ? Generated->GetSuperClass() : nullptr;
		if (!Generated || !Parent)
		{
			return;
		}
		const UObject* Cdo = Generated->GetDefaultObject();
		const UObject* ParentCdo = Parent->GetDefaultObject();
		for (TFieldIterator<FProperty> It(Generated, EFieldIteratorFlags::IncludeSuper); It; ++It)
		{
			const FProperty* Property = *It;
			if (!Property->HasAnyPropertyFlags(CPF_Edit) || !Parent->IsChildOf(Property->GetOwnerClass()))
			{
				continue;
			}
			if (Property->Identical_InContainer(Cdo, ParentCdo))
			{
				continue;
			}
			FString Value;
			Property->ExportText_InContainer(0, Value, Cdo, ParentCdo, nullptr, PPF_None);
			TSharedPtr<FJsonObject> P = MakeShared<FJsonObject>();
			P->SetStringField(TEXT("node_uri"), Uri);
			P->SetStringField(TEXT("key"), TEXT("CDO.") + Property->GetName());
			P->SetStringField(TEXT("value"), Value.Left(500));
			P->SetBoolField(TEXT("is_override"), true);
			Props.Add(MakeShared<FJsonValueObject>(P));
		}
	}

	void AddGraphs(UBlueprint* Blueprint, const FString& Root, TArray<TSharedPtr<FJsonValue>>& Nodes,
		TArray<TSharedPtr<FJsonValue>>& Edges)
	{
		TArray<UEdGraph*> Graphs;
		Blueprint->GetAllGraphs(Graphs);
		TSet<FString> Seen;
		for (UEdGraph* Graph : Graphs)
		{
			if (!Graph)
			{
				continue;
			}
			for (UEdGraphNode* GraphNode : Graph->Nodes)
			{
				UK2Node_CallFunction* Call = Cast<UK2Node_CallFunction>(GraphNode);
				UK2Node_Event* Event = Cast<UK2Node_Event>(GraphNode);
				if (!Call && !Event)
				{
					continue; // calls and events carry the wiring; other nodes stay out
				}
				FString Id = Graph->GetName() + TEXT("/") + GraphNode->GetName();
				if (Seen.Contains(Id))
				{
					continue;
				}
				Seen.Add(Id);
				const FString Uri = Root + TEXT("::") + Id;
				TSharedPtr<FJsonObject> N =
					Node(TEXT("blueprint_node"), Uri, GraphNode->GetNodeTitle(ENodeTitleType::ListView).ToString());
				N->GetObjectField(TEXT("attrs"))->SetStringField(TEXT("graph"), Graph->GetName());
				if (Event)
				{
					N->GetObjectField(TEXT("attrs"))->SetStringField(TEXT("event"), Event->GetFunctionName().ToString());
				}
				Nodes.Add(MakeShared<FJsonValueObject>(N));
				Edges.Add(MakeShared<FJsonValueObject>(Edge(Root, TEXT("CONTAINS"), UriTarget(Uri), TEXT("graph ") + Graph->GetName(), TEXT("confirmed"))));
				if (Call)
				{
					const UFunction* Function = Call->GetTargetFunction();
					Edges.Add(MakeShared<FJsonValueObject>(Edge(Uri, TEXT("CALLS"), FunctionTarget(Function),
						TEXT("K2Node_CallFunction ") + (Function ? Function->GetName() : FString(TEXT("?"))), TEXT("confirmed"))));
				}
			}
		}
	}

	void AddLevel(UWorld* World, const FString& Root, TArray<TSharedPtr<FJsonValue>>& Nodes,
		TArray<TSharedPtr<FJsonValue>>& Edges)
	{
		ULevel* Level = World ? World->PersistentLevel : nullptr;
		if (!Level)
		{
			return;
		}
		for (AActor* Actor : Level->Actors)
		{
			if (!Actor)
			{
				continue;
			}
			const FString Uri = Root + TEXT("::") + Actor->GetName();
			TSharedPtr<FJsonObject> N = Node(TEXT("scene_node"), Uri, Actor->GetActorNameOrLabel());
			N->GetObjectField(TEXT("attrs"))->SetStringField(TEXT("class_name"), Actor->GetClass()->GetName());
			N->GetObjectField(TEXT("attrs"))->SetStringField(TEXT("path"), Actor->GetActorNameOrLabel());
			Nodes.Add(MakeShared<FJsonValueObject>(N));
			Edges.Add(MakeShared<FJsonValueObject>(Edge(Root, TEXT("CONTAINS"), UriTarget(Uri), TEXT("level actor"), TEXT("confirmed"))));
			if (UBlueprint* Bp = Cast<UBlueprint>(Actor->GetClass()->ClassGeneratedBy))
			{
				Edges.Add(MakeShared<FJsonValueObject>(Edge(Uri, TEXT("INHERITS"),
					UriTarget(BlueprintUri(Bp->GetOutermost()->GetName())), TEXT("actor class"), TEXT("confirmed"))));
			}
		}
	}
}

TSharedPtr<FJsonObject> EicExport::DeletedRecord(const FString& PackageName, bool bMap)
{
	FString File;
	if (!PackageName.StartsWith(TEXT("/Game/")) ||
		!FPackageName::TryConvertLongPackageNameToFilename(
			PackageName, File, bMap ? FPackageName::GetMapPackageExtension() : FPackageName::GetAssetPackageExtension()))
	{
		return nullptr;
	}
	File = FPaths::ConvertRelativePathToFull(File);
	FString Project = FPaths::ConvertRelativePathToFull(FPaths::ProjectDir());
	FPaths::NormalizeDirectoryName(Project);
	FPaths::NormalizeFilename(File);
	if (!FPaths::MakePathRelativeTo(File, *(Project + TEXT("/"))))
	{
		return nullptr;
	}
	TSharedPtr<FJsonObject> Record = MakeShared<FJsonObject>();
	Record->SetStringField(TEXT("unit"), File);
	Record->SetStringField(TEXT("content_hash"), TEXT(""));
	Record->SetBoolField(TEXT("deleted"), true);
	return Record;
}

TSharedPtr<FJsonObject> EicExport::BuildRecord(UPackage* Package)
{
	if (!Package)
	{
		return nullptr;
	}
	const FString PackageName = Package->GetName();
	const FString Unit = UnitPath(Package);
	if (Unit.IsEmpty() || !PackageName.StartsWith(TEXT("/Game/")))
	{
		return nullptr;
	}
	TArray<TSharedPtr<FJsonValue>> Nodes, Edges, Props;
	FString Root;
	if (UWorld* World = UWorld::FindWorldInPackage(Package))
	{
		Root = LevelUri(PackageName);
		Nodes.Add(MakeShared<FJsonValueObject>(Node(TEXT("scene_node"), Root, FPackageName::GetShortName(PackageName))));
		AddLevel(World, Root, Nodes, Edges);
	}
	else if (UBlueprint* Blueprint = Cast<UBlueprint>(Package->FindAssetInPackage()))
	{
		Root = BlueprintUri(PackageName);
		TSharedPtr<FJsonObject> N = Node(TEXT("blueprint_node"), Root, Blueprint->GetName());
		const UClass* Parent = Blueprint->ParentClass;
		const FString ParentName = Parent ? FString(Parent->GetPrefixCPP()) + Parent->GetName() : FString();
		N->GetObjectField(TEXT("attrs"))->SetStringField(TEXT("class"), ParentName);
		N->GetObjectField(TEXT("attrs"))->SetStringField(TEXT("summary"),
			FString::Printf(TEXT("Blueprint %s (parent %s)"), *Blueprint->GetName(), *ParentName));
		Nodes.Add(MakeShared<FJsonValueObject>(N));
		if (Parent)
		{
			TSharedPtr<FJsonObject> T = MakeShared<FJsonObject>();
			T->SetStringField(TEXT("type"), ParentName);
			Edges.Add(MakeShared<FJsonValueObject>(Edge(Root, TEXT("INHERITS"), T, TEXT("parent class"), TEXT(""))));
		}
		AddGraphs(Blueprint, Root, Nodes, Edges);
		AddCdoOverrides(Blueprint, Root, Props);
	}
	else
	{
		return nullptr;
	}
	AddDependencies(PackageName, Root, Edges);

	TSharedPtr<FJsonObject> Record = MakeShared<FJsonObject>();
	Record->SetStringField(TEXT("unit"), Unit);
	const FString File = FPaths::Combine(FPaths::ProjectDir(), Unit);
	const FMD5Hash Hash = FMD5Hash::HashFile(*File); // identity of the saved file exported
	Record->SetStringField(TEXT("content_hash"), Hash.IsValid() ? LexToString(Hash) : FString());
	Record->SetBoolField(TEXT("deleted"), false);
	Record->SetArrayField(TEXT("nodes"), Nodes);
	Record->SetArrayField(TEXT("edges"), Edges);
	Record->SetArrayField(TEXT("props"), Props);
	return Record;
}

bool EicExport::WriteRecords(const TArray<TSharedPtr<FJsonObject>>& Records)
{
	if (Records.Num() == 0)
	{
		return true;
	}
	FString Text;
	for (const TSharedPtr<FJsonObject>& Record : Records)
	{
		FString Line;
		TSharedRef<TJsonWriter<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>> Writer =
			TJsonWriterFactory<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>::Create(&Line);
		if (FJsonSerializer::Serialize(Record.ToSharedRef(), Writer))
		{
			Text += Line + TEXT("\n");
		}
	}
	const FString Dir = FPaths::Combine(FPaths::ProjectDir(), TEXT(".eic"), TEXT("inbox"));
	IFileManager::Get().MakeDirectory(*Dir, true);
	static int32 Sequence = 0; // two writes in one millisecond must not share a name
	const FString Name = FDateTime::UtcNow().ToString(TEXT("%Y%m%dT%H%M%S%s"))
		+ FString::Printf(TEXT("-ue%04d"), ++Sequence % 10000);
	const FString Tmp = FPaths::Combine(Dir, TEXT(".") + Name + TEXT(".tmp"));
	const FString Final = FPaths::Combine(Dir, Name + TEXT(".jsonl"));
	if (!FFileHelper::SaveStringToFile(Text, *Tmp, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM))
	{
		UE_LOG(LogEicExport, Warning, TEXT("EIC: cannot write %s"), *Tmp);
		return false;
	}
	if (!IFileManager::Get().Move(*Final, *Tmp, false))
	{
		UE_LOG(LogEicExport, Warning, TEXT("EIC: cannot rename %s"), *Tmp);
		return false;
	}
	return true;
}

void FEicExporterModule::StartupModule()
{
	SavedHandle = UPackage::PackageSavedWithContextEvent.AddRaw(this, &FEicExporterModule::OnPackageSaved);
	IAssetRegistry& Registry = FModuleManager::LoadModuleChecked<FAssetRegistryModule>("AssetRegistry").Get();
	RemovedHandle = Registry.OnAssetRemoved().AddRaw(this, &FEicExporterModule::OnAssetRemoved);
	RenamedHandle = Registry.OnAssetRenamed().AddRaw(this, &FEicExporterModule::OnAssetRenamed);
}

void FEicExporterModule::ShutdownModule()
{
	UPackage::PackageSavedWithContextEvent.Remove(SavedHandle);
	if (FModuleManager::Get().IsModuleLoaded("AssetRegistry"))
	{
		IAssetRegistry& Registry = FModuleManager::GetModuleChecked<FAssetRegistryModule>("AssetRegistry").Get();
		Registry.OnAssetRemoved().Remove(RemovedHandle);
		Registry.OnAssetRenamed().Remove(RenamedHandle);
	}
}

void FEicExporterModule::OnAssetRemoved(const FAssetData& Asset)
{
	if (IsRunningCommandlet())
	{
		return;
	}
	const bool bMap = Asset.AssetClassPath.GetAssetName() == TEXT("World");
	if (TSharedPtr<FJsonObject> Record = EicExport::DeletedRecord(Asset.PackageName.ToString(), bMap))
	{
		EicExport::WriteRecords({Record});
	}
}

void FEicExporterModule::OnAssetRenamed(const FAssetData& Asset, const FString& OldObjectPath)
{
	if (IsRunningCommandlet())
	{
		return; // the new name is exported when the renamed package is saved
	}
	const bool bMap = Asset.AssetClassPath.GetAssetName() == TEXT("World");
	const FString OldPackage = FPackageName::ObjectPathToPackageName(OldObjectPath);
	if (TSharedPtr<FJsonObject> Record = EicExport::DeletedRecord(OldPackage, bMap))
	{
		EicExport::WriteRecords({Record});
	}
}

void FEicExporterModule::OnPackageSaved(const FString& PackageFileName, UPackage* Package, FObjectPostSaveContext Context)
{
	if (IsRunningCommandlet() || Context.IsProceduralSave())
	{
		return; // cooks and commandlets: the EicExport commandlet writes its own snapshot
	}
	if (TSharedPtr<FJsonObject> Record = EicExport::BuildRecord(Package))
	{
		EicExport::WriteRecords({Record});
	}
}

UEicExportCommandlet::UEicExportCommandlet()
{
	IsClient = false;
	IsEditor = true;
	LogToConsole = true;
}

int32 UEicExportCommandlet::Main(const FString& Params)
{
	FString Path = TEXT("/Game");
	FParse::Value(*Params, TEXT("path="), Path);
	IAssetRegistry& Registry = FModuleManager::LoadModuleChecked<FAssetRegistryModule>("AssetRegistry").Get();
	Registry.SearchAllAssets(true);
	TArray<FAssetData> Assets;
	Registry.GetAssetsByPath(FName(*Path), Assets, true);
	TArray<TSharedPtr<FJsonObject>> Records;
	for (const FAssetData& Asset : Assets)
	{
		const FString ClassName = Asset.AssetClassPath.GetAssetName().ToString();
		if (ClassName != TEXT("Blueprint") && ClassName != TEXT("World") && ClassName != TEXT("WidgetBlueprint"))
		{
			continue;
		}
		UPackage* Package = LoadPackage(nullptr, *Asset.PackageName.ToString(), LOAD_None);
		if (TSharedPtr<FJsonObject> Record = EicExport::BuildRecord(Package))
		{
			Records.Add(Record);
		}
		if (Records.Num() >= 200) // keep files small, and let loaded packages go
		{
			EicExport::WriteRecords(Records);
			Records.Reset();
			CollectGarbage(GARBAGE_COLLECTION_KEEPFLAGS);
		}
	}
	EicExport::WriteRecords(Records);
	UE_LOG(LogEicExport, Display, TEXT("EIC: export finished for %s"), *Path);
	return 0;
}
