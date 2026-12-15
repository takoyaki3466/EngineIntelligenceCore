#include "HealthComponent.h"

void UHealthComponent::Heal(float Amount)
{
	MaxHealth = FMath::Max(MaxHealth, Amount);
}
