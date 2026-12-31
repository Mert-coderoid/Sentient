# Kişisel asistan: ilk sürüm

Bu belge, çatalın Sentient'e eklediği proaktif asistanı anlatır: parçalar, veri akışı, model kullanımı, sınırlar ve doğrulama durumu. Genel mimari için [ARCHITECTURE.md](ARCHITECTURE.md), dışarı ne gittiği için [PRIVACY.md](PRIVACY.md).

Durum: 31.12.2026. Kişisel ayarlar ve veriler bu depoda değildir.

## Ne yapar

Kullanıcının mailini, notlarını, görevlerini, kod oturumlarını, depolarını ve takvimini bu bilgisayarda okur. Kimin kimden ne beklediğini bir defterde tutar. Zamanı gelince telefona Türkçe, ne yapılacağını söyleyen kısa bir bildirim gönderir. Kendiliğinden mail göndermez, silmez, ödemez, push yapmaz.

## Tek akış

```
kaynaklar ──► bakış (20 dakikada bir) ──► defter (SQLite) ──► bildirim ──► telefon
                     │                         ▲                               │
                     ▼                         │                               ▼
               yerel model ──► bekleyen satırlar ──► saatli kontrol       kullanıcının cevabı
               (ücretsiz)                            (Sonnet, günde 3)     (tamam, ertele, yanlış)
```

1. **Bakış** (`signals/service.py`, `look`): 20 dakikada bir her kaynağı okur. Önceki hâlinden farkı bulur, yeni olmayan hiçbir şey işlenmez.
2. **Anlama** (`signals/ledger.py`): Yeni yazışmayı, not satırını ve kod asistanına yazılan mesajı yerel model okur. Bir bakışta en çok 4 soru başlar, günde en çok 60. Sıra kaynaklar arasında paylaşılır.
3. **Defter** (`signals` tablosu): Her iş bir sahibe, bir kaynağa ve dayandığı cümleye bağlıdır. İş yalnız kanıtla ya da kullanıcının sözüyle kapanır.
4. **Saatli kontrol** (`proactivity/service.py`, `heartbeat`): 09.00, 14.00 ve 19.00'da tek Sonnet çağrısı. Aynı çağrı hem öneri arar hem yerel modelin seçtiği en çok 12 satırı türüne ayırır. Yeni bir şey yoksa çağrı yapılmaz; yalnız bekleyen satır varsa çağrı sadece onları taşır.
5. **Hafıza** (`facts` tablosu): Karar, kural, sorun, ihtiyaç ve çözüm olarak ayrılan satırlar kaynağıyla kaydedilir. Kelimeler satırda aynen geçmiyorsa kayıt yapılmaz. Yerel model iki kayıt arasında yalnız çelişki şüphesini işaretler, hiçbir kaydı devre dışı bırakmaz; kararı gece bakımı ya da kullanıcı verir.
6. **Bildirim** (`tell`, `ntfy/service.py`): Kod karar verir, cümleyi yerel çevirmen Türkçeleştirir. Gece 22.00–08.00 arası sessizdir.

## Bildirim türleri

| Tür | Ne zaman | Kim üretir |
|---|---|---|
| Tek iş | İşin günü gelince ya da beklenen cevap gecikince | Kod ve yerel model |
| Çalışma başlangıcı | Bir projede günün ilk mesajı yazılınca, o müşterinin beklediği işler birlikte | Kod ve yerel model |
| Toplantı hazırlığı | Toplantıdan 90 dakika önce; sessiz saate düşerse önceki akşam | Kod ve yerel model |
| Kontrol önerisi | Saatli kontrolde, kanıt gösterebiliyorsa | Sonnet |
| Geri soru | Söylenecek başka şey yoksa: „bunu doğru mu kapattım?“ | Kod ve yerel model |

Kuralların ürettiği bildirim günde en çok 5'tir; çalışma başlangıcı bunun içinde en çok 2, toplantı hazırlığı günde en çok 4 kez gelir.

## Kaynaklar

| Kaynak | Nasıl okunur | Claude görür mü |
|---|---|---|
| İş maili | IMAP, salt okunur | Hayır |
| Mail ekleri | Yazışma okunurken, her dosya bir kez, ayrı süreçte | Hayır |
| Proje günlükleri | Dosyadan, yalnız yeni satırlar | İzinli projelerin seçilen satırları |
| Claude Code ve Codex | Oturum dosyalarından, yalnız yeni kullanıcı mesajları | İzinli projelerde seçilenler, süzülerek |
| Git, GitHub, Herdr | Yerel komutlarla | İzinli projeler |
| Joplin, kişisel Odoo | Yerel veritabanından | İzinli defter ve projeler |
| Tarayıcı geçmişi | Yerel dosyadan | Hayır |
| Google Takvim | Gizli iCal adresi, salt okunur | Yalnız saat ve başlık; özel etkinlik „dolu“ |

## Model kullanımı

| Model | Nerede | İş | Sınır |
|---|---|---|---|
| Qwen3 4B Instruct | Bu bilgisayar | Yazışma ve satır okuma, kanıt ve dil denetimi | Günde 60 soru |
| BGE-M3 | Bu bilgisayar | Benzer kayıtları bulma | Yalnız yeni metin |
| Hy-MT2 | Bu bilgisayar | Bildirim cümlesini Türkçeleştirme | Bildirim başına |
| Tesseract, Whisper | Bu bilgisayar | Görüntü ve ses okuma | Dosya başına 45 saniye, günde 40 dosya; ses yalnız istenince |
| Sonnet 5.6 | Anthropic | Saatli kontrol, sohbet | Günde 4 otomatik çağrı, çağrı başına 15.000 girdi tokenı |
| Haiku 5.5 | Anthropic | Aşağıdaki küçük işler | Günde 12 otomatik çağrı, çağrı başına 6.000 girdi tokenı |

Kendiliğinden Haiku çağırabilen yerler: 6 saatte bir **yeni Sentient sohbeti** varsa özeti (`memory/episodic.py`), gece 03.00'te **hafıza değiştiyse** en çok 4 çağrı (`memory/dreaming.py`), haftada bir kullanıcı profili (`evolution/service.py`), türü belirsiz bir kontrol önerisinin adı (`standardize_type`). Mail, not ve oturum için ayrı Haiku ya da Sonnet çağrısı yoktur.

Aylık 30 dolarlık sınır bütün çağrıları kapsar. Harcama defteri okunamazsa çağrı yapılmaz (`llm/limits.py`). Başka ücretli sağlayıcıya geçiş yoktur.

## Dışarı gitmeyenler

Mail metni, mail ekleri, mailden çıkan işler, tarayıcı geçmişi ve özel projeler yerelde kalır. Oturuma yapıştırılmış mail metni de mail kayıtlarıyla karşılaştırılıp ayıklanır. Şifre, anahtar, doğrulama kodu ve banka bilgisi her çıkışta süzülür. Şifre listesi okunamazsa hiçbir şey okunmaz ve gönderilmez.

## Komutlar

| Komut | Ne gösterir |
|---|---|
| `sentient report --days 7` | Okunan, seçilen, gönderilen, hatırlanan, hatalar, tüketim |
| `sentient limits` | Ücretli çağrılar ve ay toplamı |
| `sentient prep "proje"` | Bir müşteriyle iki tarafın açık işleri ve kararlar |
| `sentient sessions "kelime"` | Eski Claude Code ve Codex oturumlarında arama |
| `sentient read dosya` | Görüntü, tarama, Office dosyası ya da ses kaydındaki metin |
| `sentient calendar` | Takvimi ekleme, denetleme, çıkarma |
| `sentient closed`, `sentient links` | Kendi kapattığı ve bağladığı işler; yanlışları geri alma |

## Bozulunca ne olur

| Durum | Sonuç |
|---|---|
| Bir kaynak okunamaz | O kaynağın işleri olduğu gibi kalır, raporda `unread_sources` artar |
| Yerel model kapalı | Yeni mesajlar sırada bekler, model açılınca kaldığı yerden sürer |
| Yerel model bozuk cevap verir | Hiçbir sonuç çıkarılmaz, sonra yeniden sorulur |
| Çevirmen kapalı | Türkçe kurulamayan bildirim gönderilmez, en çok 3 kez denenir |
| Ücretli çağrı sınırı dolar | Çağrı reddedilir, bekleyen satırlar ertesi kontrole kalır |
| Bilgisayar kapalıydı | Açılınca en çok 30 gün geriye bakar |

## Doğrulama durumu

Üç basamak ayrıdır: **canlı** (gerçek veriyle, çalışan serviste görüldü), **prova** (gerçek verinin kopyasında, gerçek modellerle çalıştı), **test** (yalnız otomatik testte).

| İşlev | Durum |
|---|---|
| Mail, günlük, oturum, Git, görev okuma ve iş çıkarma | Canlı |
| Telefona bildirim ve düğmeler | Canlı; bildirim gitti, henüz bir cevap verilmedi |
| Mail eklerini okuma, tekrarı ve logoyu atlama | Canlı |
| Harcama sınırı ve sınır dolunca durma | Canlı |
| Kanıtla kapatma | Canlı, tek örnek |
| Saatli kontrolde satır ayırma ve hafızaya yazma | Prova |
| Takvim, toplantı hazırlığı | Prova, uydurma takvimle |
| Çalışma başlangıcı bildirimi | Prova |
| Hafıza kayıtlarını karşılaştırma, kararın uygulandığını izleme | Prova |
| Saatli kontrolün önerisi | Prova; ilk denemede kanıt denetimi eledi, düzeltilen hâli ücretli modelle henüz denenmedi |
| Gece bakımı, haftalık profil | Test; hafıza boş olduğu için hiç çalışmadı |
| Kullanıcı cevabından öğrenme | Test |
| Türkçe ve İngilizce görüntü okuma | Dil paketleri kurulunca denenecek |

### Bilinen zayıflıklar

- Yerel kanıt denetimi küçük bir modeldir. Doğru bir iddiayı eleyebilir, „gönder“ ile „gönderildi“ ayrımını her zaman yapamaz.
- Bir cevap yarıda kesilirse sayılmaz, daha sonra yeniden sorulur.
- Deneme çağrıları da günlük otomatik çağrı sınırından düşer. Deneme yapılan gün bir saatli kontrol eksik kalabilir.

### Bilerek kapalı olanlar

Her mesajdan sonra hafıza çıkarma, mail başına model çağrısı, otomatik sohbet başlığı, beceri denetimi, Sentient'in kendi mail ve takvim bağlantıları, eski takip mekanizması (`followups`) ve sabah özeti. Son ikisi defter ve saatli kontrolle aynı işi yapardı.

### Sonraki aşama

ChatGPT, WhatsApp, Gmail ve toplantı kayıtları ilk sürümün dışındadır.
