using System.Collections.Generic;
using UnityEngine;

public class PlayerController : MonoBehaviour
{
    public float MoveSpeed = 5f;
    public int maxHealth = 100;
    [SerializeField] private HealthBar healthBar;
    private List<IRefreshable> refreshables = new List<IRefreshable>();
    private int health;

    void Start()
    {
        health = maxHealth;
    }

    public void ApplyDamage(int amount)
    {
        health -= amount;
        healthBar.SetValue(health);
        if (health <= 0)
        {
            SendMessage("OnDeath");
        }
    }

    public void RefreshAll()
    {
        foreach (var r in refreshables)
        {
            r.Refresh();
        }
        Debug.Log("refreshed");
    }

    void OnDeath()
    {
        var ui = FindObjectOfType<GameOverUI>();
        ui.ShowGameOver();
    }
}
