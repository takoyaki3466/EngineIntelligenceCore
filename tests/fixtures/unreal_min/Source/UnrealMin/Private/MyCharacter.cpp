#include "MyCharacter.h"
#include "HealthComponent.h"
#include "UObject/ConstructorHelpers.h"

AMyCharacter::AMyCharacter()
{
	HealthComp = CreateDefaultSubobject<UHealthComponent>(TEXT("Health"));
	static ConstructorHelpers::FObjectFinder<UStaticMesh> Rock(TEXT("/Game/Meshes/SM_Rock.SM_Rock"));
}

void AMyCharacter::TakeHit(float Damage)
{
	Health -= Damage;
	HitCount++;
	if (Health <= 0.f)
	{
		Die();
	}
}

void AMyCharacter::Die()
{
	OnDied.Broadcast(this);
	UClass* Fx = LoadClass<AActor>(nullptr, TEXT("/Game/Blueprints/BP_Explosion.BP_Explosion_C"));
	GetWorld()->SpawnActor<AActor>(Fx, GetActorTransform());
	HealthComp->Heal(0.f);
}
