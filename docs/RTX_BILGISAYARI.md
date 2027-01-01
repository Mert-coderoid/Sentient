# RTX'li bilgisayarı yardımcı yapmak

Durum: rafta. Oyun bilgisayarı olduğu ve sürekli açık durmadığı için hiçbir şey kurulmaz, mimari ona bağlanmaz (karar, 01.01.2027). Cihaz ağda değil, yetkisi yok, hiçbir veri gönderilmiyor. Sentient yerel modeli bugün yalnız kendi bilgisayarında kabul eder (`llm/locality.py`, `signals/service.py` içindeki `_here`).

## RTX'li bilgisayarda (Windows, bir kez)

1. [Tailscale](https://tailscale.com/download/windows) ve [Ollama](https://ollama.com/download/windows) kurulur; Tailscale'de aynı hesapla oturum açılır.
2. PowerShell'de model indirilir ve kapı yalnız Tailscale'e açılır. Ollama kendi makinesinin içinde kalır, ev ağından ve internetten görünmez:

   ```powershell
   ollama pull qwen3:4b-instruct
   tailscale serve --bg --tcp 11434 tcp://127.0.0.1:11434
   ```

   Geri alma: `tailscale serve reset`.
3. Tailscale yönetim sayfasında erişim kuralı yazılır: 11434 kapısına yalnız Sentient'in çalıştığı bilgisayar girebilir. Kural yazılmadan ağdaki her cihaz modele soru sorabilir.

## Bu bilgisayarda

`python3 tools/rtx_check.py <100.x.y.z>` yalnız uydurma metin gönderir; sürümü, modelleri, hızı ve işin ekran kartında olup olmadığını yazar.

## Onaydan sonra yapılacak

Tek bir cihaz adresi ayara yazılır. Cihaz açıksa yerel modelin soruları oraya gider, kapalıysa bu bilgisayar sürdürür. Gönderilen metin parolalardan arındırılmış olur; o bilgisayarda saklanmaz, ama Ollama'nın belleğinden geçer. Bu yüzden gerçek veri ayrıca onaylanır.
