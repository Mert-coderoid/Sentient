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

Günlük 4 Sonnet hakkının tamamı planlıdır: 09.00, 14.00 ve 19.00 kontrolleri ile günde en çok bir acil kontrol. Deneme kurulumları (`environment: test` ya da `dev`) aynı toplamdan sayılır ama canlının payına dokunamaz: `daily_test_automatic_calls` ve `monthly_test_usd` ayarları 0'dır, yani deneme kurulumu ücretli çağrı yapamaz. Bir deneme gerekirse bu iki ayar bilerek açılır; toplam sınır yine değişmez.

Yerel modelin günde 60 sorusunun 10'u bildirim denetimine, kalan 50'nin en az yarısı gündüze ayrılır (`signals/service.py`, `_allowed`). Böylece gece biriken eski kayıtlar gündüz gelen mailin sırasını tüketemez.

## Dışarı gitmeyenler

Mail metni, mail ekleri, mailden çıkan işler, tarayıcı geçmişi ve özel projeler yerelde kalır. Oturuma yapıştırılmış mail metni de mail kayıtlarıyla karşılaştırılıp ayıklanır. Şifre, anahtar, doğrulama kodu ve banka bilgisi her çıkışta süzülür. Şifre listesi okunamazsa hiçbir şey okunmaz ve gönderilmez.

### Toplantı metinleri

Toplantı metinleri proje klasörlerinde adından bulunur (`meetings.folder_names`, `meetings.file_words`), kopyaları ayıklanır ve „Toplantılar“ sayfasında doğal dille aranır. Sonuçta tarih, müşteri, proje ve özgün dosya görünür. Hiçbir ses kaydı işlenmez, hiçbir ücretli model çağrılmaz.

Metinlerin yerelde kalması dört ayrı şeye dayanır:

1. Dizin ayrı bir dosyadadır (`~/.sentient/private/meetings.db`). `folder_search`, `folder_read`, `worklog.related()`, iş günlüğü, saatli kontrol ve MCP yalnız ana veritabanını okur.
2. `meetings.enabled` açıkken olağan klasör dizini toplantı metinlerini almaz; proje sonradan klasör olarak eklense de.
3. Embedding modeli bu bilgisayarda değilse metin gönderilmez, arama yalnız kelimeyle sürer.
4. Dizini yalnız sayfanın üç adresi okur. Başka bir kod okumaya başlarsa `tests/meetings` kırmızı yanar.

Sınır: `execute_code` aracı bu bilgisayarda kullanıcının yetkisiyle çalışır ve her çalıştırma ayrıca onay ister. Onaylanan bir betik her dosyayı okuyabilir. Toplantıdan bir parçayı sohbete elle yapıştırmak da onu Claude'a gönderir. Dizin yedeğe girmez; gerekirse dosyalardan yeniden kurulur.

### Telefon bildirimleri ve cevapsız aramalar

Telefonun bildirimleri KDE Connect üzerinden okunur ve „Telefon“ sayfasında görünür (`handset` ayarları). Kayıt toplantı metinleri gibi ayrı bir dosyadadır (`~/.sentient/private/phone.db`), yedeğe girmez ve 90 gün sonra silinir. Hiçbir model, araç, saatli kontrol ya da MCP bu dosyayı okumaz; telefona hiçbir şey yazılmaz.

- **İzin listesi:** Uygulama, bildirimin kimliğindeki paket adından tanınır. Listede olmayan uygulamanın başlığı ve metni hiç istenmez.
- **Eleme:** Kod, şifre, giriş bağlantısı, banka ya da ödeme bilgisi içeren ve buna benzeyen mesaj kaydedilmeden tümüyle atılır, yalnız sayısı tutulur. Şifre sorusundan sonraki kısa cevap da atılır. Kalan mesajda telefon numarası, adres ve bağlantı yolu gizlenir. Kural bilerek geniştir: sıradan bir mesaj da elenebilir.
- **Mükerrer:** WhatsApp aynı bildirimi günceller. Yalnız yeni eklenen mesaj kaydedilir; yeniden bağlanma ve yeniden başlatma tekrar üretmez.
- **Cevapsız arama:** Arayan yeniden arar ve arama açılırsa kendiliğinden kapanır. Arayanın sonradan yazması gösterilir ama aramayı kapatmaz.
- **Kopukluk:** Telefona ulaşılamayan ve bilgisayarın kapalı ya da uykuda olduğu aralıklar listelenir. Aralık bitince yalnız telefonda hâlâ duran bildirimler gelir. Arada okunan ya da silinenler kaybolur ve sayıları bilinemez.

Sınır: KDE Connect kullanıcının başlattığı aramaları bilgisayarda duyurmaz. Geri dönüş ancak „Geri aradım“ düğmesiyle ya da karşı tarafın yeniden aramasıyla kapanır.

## Komutlar

| Komut | Ne gösterir |
|---|---|
| `sentient report --days 7` | Okunan, seçilen, gönderilen, hatırlanan, hatalar, tüketim |
| `sentient limits` | Ücretli çağrılar ve ay toplamı |
| `sentient prep "proje"` | Bir müşteriyle iki tarafın açık işleri ve kararlar |
| `sentient sessions "kelime"` | Eski Claude Code ve Codex oturumlarında arama |
| `sentient read dosya` | Görüntü, tarama, Office dosyası ya da ses kaydındaki metin |
| `sentient calendar` | Takvimi ekleme, denetleme, çıkarma |
| `sentient phone` | Telefonu bağlama kodu; `--forget` bağlantıları keser |
| `sentient closed`, `sentient links` | Kendi kapattığı ve bağladığı işler; yanlışları geri alma |

## Telefondan kullanım

Arayüz yalnız Tailscale ağından açılır (`tailscale serve --http=7777`); internete ve ev ağına açık değildir. Telefon bir kez, 8 rakamlı kodla bağlanır. Kod 10 dakika geçerlidir ve bir kez kullanılır. Motorun kendi anahtarı ağdan kabul edilmez, bildirim adreslerinde anahtar ya da kod bulunmaz. `sentient phone --forget` bütün telefonların bağlantısını keser. Ayarlar: `gateway.phone_login`, `gateway.phone_url`.

Kodu almak için bilgisayarın başında olmak gerekmez:

| Durum | Yol |
|---|---|
| İlk bağlantı ya da kaybolan oturum | Giriş sayfasındaki „Bana kod gönder“. Kod önce ayarlarda adı yazılı eşli telefonun panosuna gider (KDE Connect), yeniden istenirse ntfy bildirimi olarak gelir |
| İki kanal da kapalı | Sayfa bunu söyler; kod yalnız bilgisayarda `sentient phone` ile alınır |
| Hiç tanıtılmamış yeni telefon | Güvenilecek kanal yoktur. Kod, daha önce tanıtılmış telefona gider ya da bilgisayarda okunur |
| Oturum | Süresi dolmaz; `--forget` ile ya da tarayıcı verisi silinince biter |

Uzaktan verilen iş telefon kopunca durmaz. Onay gerekirse „Onay gerekiyor“ kaydı oluşur ve ntfy haber verir; dokununca bildirim sayfası açılır, neyin onaylandığı orada tam görünür ve cevap yalnız orada verilir. Pencereye bakan kullanıcıya bildirim ancak 20 saniye cevapsız kalırsa gider. Görevin planı, sorusu, sonucu ve hatası, hatırlatmalar ve kapalı pencerede biten cevap da haber verilir. Bildirimde yalnız sabit cümle, görevin adı ya da hatırlatmanın metni bulunur (`ntfy/service.py`, `send_notices`).

Komutlar ve betikler `terminal.hidden_folders` içindeki klasörleri, Sentient'in kendi verisini ve toplantı metinlerini boş görür; onay verilmiş olması bunu değiştirmez (`sandbox/fence.py`, bubblewrap gerekir). Koruma dalgınlığa ve kandırılmaya karşıdır: kaçmak için yazılmış bir komut kullanıcının başka programlarından veri isteyebilir, bu yüzden asıl sınır onaydır.

Kodu yalnız `gateway.phone_login` hesabı isteyebilir, 10 dakikada en çok 3 kez. Kod isteğin cevabında ve günlükte yer almaz. Her yeni bağlantı ntfy ile haber verilir (`gateway/trusted.py`).

Bildirime dokununca:

- **Paylaşılabilen bildirim** normal sohbette açılır. Aynı bildirim sonra hep aynı sohbete götürür.
- **Özel bildirim** (posta, posta içeren hazırlık) özel sohbette açılır. Yerel model yazışmayı ve eklerinin metnini salt okunur açar, Türkçe cevaplar. Hiçbir ücretli model çağrılmaz; konuşma `private_talks` tablosunda 90 gün durur, sohbet geçmişine, aramaya, özetlere ve hafızaya girmez. Yalnız taslak yazar, göndermez.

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
| Telefona bildirim ve düğmeler | Canlı; 31.12.2026 sabahı „Detaylar“ ve „Değerlendir“ basışları ulaştı, değerlendirmenin kendisi henüz gelmedi |
| Mail eklerini okuma, tekrarı ve logoyu atlama | Canlı |
| Harcama sınırı ve sınır dolunca durma | Canlı |
| Kanıtla kapatma | Canlı, tek örnek |
| Saatli kontrolde satır ayırma ve hafızaya yazma | Canlı; 31.12.2026 08.00 ve 09.00: 20 satırdan 10 hafıza kaydı, 1 bekleyen iş, 9 eleme |
| Takvimi okuma | Canlı, 31.12.2026'dan beri |
| Toplantı hazırlığı | Prova, uydurma takvimle; ilk gerçek toplantıda görülecek |
| Telefon bildirimleri ve cevapsız aramalar | Prova, uydurma KDE Connect ve simüle saatle; gerçek bildirim henüz okunmadı |
| Çalışma başlangıcı bildirimi | Prova |
| Hafıza kayıtlarını karşılaştırma, kararın uygulandığını izleme | Prova |
| Saatli kontrolün önerisi | Canlıda bir öneri üretildi, değeri %62 bulunduğu için (sınır %70) gönderilmedi; gönderilen bir öneri henüz yok |
| Gece bakımı | Canlıda hatasız bitti (4 kayıt baktı); birleştirme ve çelişki çözme prova: uydurma kayıtlarla, yerel modelle (31.12.2026) |
| Haftalık profil | `evolution.profile_own_words` açıkken kayıtlar kelimesi kelimesine yazılır, model çağrılmaz. Testle doğrulandı; canlıdaki ilk çalışması 06.01.2027 akşamı |
| Tailscale üzerinden erişim ve kodla giriş | Canlı; gerçek telefon 31.12.2026 16.54'te, sayfadan istenen kodla mobil veri üzerinden bağlandı |
| Özel posta sohbeti | Canlı serviste gerçek bir yazışmayla denendi: cevap Türkçe, sohbet tablosuna kayıt yok, ilk söz sayfa açıkken 1–2 saniye, soğukken 41 saniye |
| Onay, görev, hatırlatma ve „cevabın hazır“ bildirimi | Test: telefon kopunca iş sürüyor, onay bildirim olarak bekliyor, sonuç haber veriliyor. Hatırlatma canlıda ntfy'a ulaştı (31.12.2026); gerçek bir onay ve görev henüz görülmedi |
| Komut ve betiklerden gizlenen klasörler | Canlı hesapta ölçüldü (31.12.2026): 22 klasör boş, 4 dosya ve 133 toplantı metni 0 bayt göründü; Git, servisler ve Herdr çalıştı |
| Toplantı metinlerinde arama | Canlı; 127 metin, 2.536 bölüm. Özetlerden alınan 40 başlığın 39'unda doğru toplantı ilk sırada. Aynı başlıkla konuşma metninin kendisi 40'ta 9 kez ilk sırada, 19 kez ilk 12'de |
| Telefon ekranı | Uydurma verili kopyada, 393 piksel genişlikte ve dokunarak denendi: menü, sohbet, dosya ekleme, geçmiş, görev, hafıza, bildirim, ayarlar. Gerçek telefonda denenmedi |
| Kullanıcı cevabından öğrenme | Prova, uydurma puanla 12 gün ileri: „Gereksiz“ ve „Zaten biliyorum“ denen iş yeniden söylenmedi, puansız olan 8. gün yeniden söylendi |
| Türkçe, İngilizce ve Almanca görüntü okuma | Paketler 31.12.2026'da kuruldu, örnek görüntüler okundu (Almancada bir harf yanlış); gerçek bir ekte henüz görülmedi |

### Bilinen zayıflıklar

- Yerel kanıt denetimi küçük bir modeldir. Doğru bir iddiayı eleyebilir, „gönder“ ile „gönderildi“ ayrımını her zaman yapamaz.
- Bir cevap yarıda kesilirse sayılmaz, daha sonra yeniden sorulur.
- Sonnet, bir kez yapılacak işi ya da başkasının isteğini „kural“ sanabilir. 31.12.2026'da 10 kaydın 2'si böyleydi; talimat düzeltildi, sonucu sonraki kontrolde görülecek.
- Özel sohbeti cevaplayan yerel model küçüktür: Türkçesi yer yer tutuktur, uzun yazışmanın yalnız son 6 mesajını ve yaklaşık 4.500 harfini okur. Cevap, aynı sayfadaki „Yazışmayı göster“ ile aslından denetlenir.
- Arayüz çevirisi sözlükten gelir (`desktop/src/i18n/tr.json`); sözlükte olmayan metin İngilizce kalır.
- HTTPS olmadığı için telefonda mikrofon ve kamera çalışmaz (bilerek ertelendi).
- Hafıza kaydının projesi, konuşmanın yapıldığı klasörden gelir. Başka bir projenin klasöründe konuşulan konu o projenin adıyla yazılır.

### Bilerek kapalı olanlar

Her mesajdan sonra hafıza çıkarma, mail başına model çağrısı, otomatik sohbet başlığı, beceri denetimi, Sentient'in kendi mail ve takvim bağlantıları, eski takip mekanizması (`followups`) ve sabah özeti. Son ikisi defter ve saatli kontrolle aynı işi yapardı.

### Sonraki aşama

ChatGPT, WhatsApp, Gmail ve toplantı ses kayıtları henüz bağlı değildir.
