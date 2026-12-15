using UnityEngine;

public class HealthBar : MonoBehaviour, IRefreshable
{
    public float maxValue = 100f;
    public Sprite icon;
    private float current;

    public void SetValue(float value)
    {
        current = Mathf.Clamp(value, 0f, maxValue);
        Refresh();
    }

    public void Refresh()
    {
    }
}
