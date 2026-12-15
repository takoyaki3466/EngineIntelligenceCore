using UnityEngine;

public class GameOverUI : MonoBehaviour, IRefreshable
{
    public void ShowGameOver()
    {
        gameObject.SetActive(true);
        Refresh();
    }

    public void Refresh()
    {
    }
}
