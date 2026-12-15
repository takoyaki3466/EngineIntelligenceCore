#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Character.h"
#include "MyCharacter.generated.h"

class UHealthComponent;

DECLARE_DYNAMIC_MULTICAST_DELEGATE_OneParam(FOnDied, AMyCharacter*, Who);

UCLASS(Blueprintable)
class UNREALMIN_API AMyCharacter : public ACharacter
{
	GENERATED_BODY()

public:
	AMyCharacter();

	UFUNCTION(BlueprintCallable, Category = "Combat")
	void TakeHit(float Damage);

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Combat")
	float Health = 100.f;

	UPROPERTY(BlueprintAssignable)
	FOnDied OnDied;

	UPROPERTY(VisibleAnywhere)
	UHealthComponent* HealthComp;

	int32 HitCount = 0;

private:
	void Die();
};
