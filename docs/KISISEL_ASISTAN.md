# Kişisel asistan: ilk sürüm

Bu belge, çatalın Sentient'e eklediği proaktif asistanı anlatır: parçalar, veri akışı, model kullanımı, sınırlar ve doğrulama durumu. Genel mimari için [ARCHITECTURE.md](ARCHITECTURE.md), dışarı ne gittiği için [PRIVACY.md](PRIVACY.md).

Durum: 01.01.2027. Süren ve ertelenen işler [YOL_HARITASI.md](YOL_HARITASI.md) içindedir. Kişisel ayarlar ve veriler bu depoda değildir.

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
2. **Anlama** (`signals/ledger.py`): Yeni yazışmayı, not satırını ve kod asistanına yazılan mesajı yerel model okur. Bir bakışta en çok 4 soru başlar, günde en çok 60; bilgisayar boştayken ek çalışma olur. Sıra kaynaklar arasında paylaşılır.
3. **Defter** (`signals` tablosu): Her iş bir sahibe, bir kaynağa ve dayandığı cümleye bağlıdır. İş yalnız kanıtla ya da kullanıcının sözüyle kapanır.
4. **Saatli kontrol** (`proactivity/service.py`, `heartbeat`): 09.00, 14.00 ve 19.00'da tek Sonnet çağrısı. Aynı çağrı hem öneri arar hem yerel modelin seçtiği en çok 12 satırı türüne ayırır. Yeni bir şey yoksa çağrı yapılmaz; yalnız bekleyen satır varsa çağrı sadece onları taşır.
5. **Hafıza** (`facts` tablosu): Karar, kural, sorun, ihtiyaç ve çözüm olarak ayrılan satırlar kaynağıyla kaydedilir. Kelimeler satırda aynen geçmiyorsa kayıt yapılmaz. Yerel model iki kayıt arasında yalnız çelişki şüphesini işaretler, hiçbir kaydı devre dışı bırakmaz; kararı gece bakımı ya da kullanıcı verir.
6. **Bildirim** (`tell`, `ntfy/service.py`): Kod karar verir, cümleyi yerel çevirmen Türkçeleştirir. Gece 22.00–08.00 arası sessizdir.

## Sohbet kullanıcıyı nereden tanır

Her soruda bütün geçmiş gönderilmez. Sohbetin başına yalnız küçük bir harita konur, içerik gerektikçe araçla okunur:

| Katman | İçeriği | Nereden gelir |
|---|---|---|
| Kimlik | Ad, dil, saat dilimi, profil cümleleri | `USER.md`, kullanıcı modeli (haftada bir, kullanıcının kendi notlarından; her parça bir kez okunur) |
| Çalışma haritası | Projeler ve son çalışma günleri, hangi aracın neye baktığı | `worklog/service.py`, `overview`; model çağrısı yok |
| Hafıza | Soruya uyan kayıtlar; sorudaki projenin kayıtları da | `memory/scopes.py`, `with_named` |
| Araçlar | `find_everywhere` ve `open_source` (bütün kaynaklar, aşağıda), `folder_search` (günlükler), `work_recent` (son işler), `sessions_search` (eski oturumlar), `open_duties` (açık işler ve takvim), `terminal_run` | Her istekte vardır (`agent/toolselect.py`) |

Hafıza kaydı, oturumun açıldığı klasöre değil işin ait olduğu projeye yazılır (`signals/talks.py`, `Place.work`). Projeye ait kural başka projede görünmez. Müşterinin isteği ve asistanın önerisi kullanıcının tercihi sayılmaz. Uzun sohbet 15.000 token sınırını aşarsa istek reddedilmez; yer açılır („Bir istekte ne kadar yer var“ bölümü).

## Bilgisayarda iş yapma

Asistan `terminal_run` ile çalışır. Dar bir okuma listesi sormadan, ağsız ve yazamadan çalışır. Kalan her komut telefondan onay ister; kart komutu, amacını ve etkisini gösterir, onay yalnız o komut için bir kez geçerlidir. `git push`, `sudo`, `ssh` ve mail göndermek onayla da çalışmaz. Başlangıç klasörleri erişim sınırı değildir: sınırı `terminal.write_folders` ve `terminal.hidden_folders` belirler. Şifreye benzeyen çıktı modele gitmeden maskelenir.

## Bildirim türleri

| Tür | Ne zaman | Kim üretir |
|---|---|---|
| Tek iş | İşin günü gelince ya da beklenen cevap gecikince | Kod ve yerel model |
| Çalışma başlangıcı | Bir projede günün ilk mesajı yazılınca, o müşterinin beklediği işler birlikte | Kod ve yerel model |
| Toplantı hazırlığı | Toplantıdan 90 dakika önce; sessiz saate düşerse önceki akşam | Kod ve yerel model |
| Kontrol önerisi | Saatli kontrolde, kanıt gösterebiliyorsa | Sonnet |
| Geri soru | Söylenecek başka şey yoksa: „bunu doğru mu kapattım?“ | Kod ve yerel model |

Kuralların ürettiği bildirim günde en çok 5'tir; çalışma başlangıcı bunun içinde en çok 2, toplantı hazırlığı günde en çok 4 kez gelir.

Mailden çıkarılan bir iş, kullanıcıya söylenmeden önce maillerle bir kez daha karşılaştırılır (`signals/vet.py`). Yerel modele dar sorular sorulur: bu cümleye göre iş kimde, o taraf sonradan bu konuda ne yazdı? Emin olunamayan iş söylenmez; „Açık işler“ sayfasında „Emin olmadıklarım“ bölümünde durur. Kapatmak için iki ayrı sorunun aynı cevabı vermesi gerekir. Posta kutusu okunamıyorsa mail işleri söylenmez.

### Tek sohbet, bütün kaynaklar

Ayrı özel sohbet yoktur. `find_everywhere` mail, mail eki, telefon mesajı, toplantı, belge, dosya, günlük, Joplin notu, Odoo görevi, Git kaydı, takvim, açık iş, kod oturumu, eski sohbet ve hafızada aynı anda arar; kelimeyle ya da yalnız kişi adıyla. Sonuçlar kısa parçalardır. `open_source` seçilenin aslını açar: mailde yazışmanın bütününü, eklerin metnini ve son mesajı kullanıcının mı yazdığını verir. Her bildirim olağan sohbette açılır; model `notice:<kimlik>` ile dayandığı maili ve işin bugün açık mı kapalı mı olduğunu okur.

- İçerik yalnız kullanıcı sorunca ve yalnız ilgili parçalar hâlinde gider. Saatli kontrol, bildirimler ve profil öğrenme eskisi gibidir: mail, telefon ve toplantı metni almazlar.
- Kullanıcının paylaşıma açmadığı projeler ve görevleri, takvimde özel işaretli etkinlikler ve tarayıcıdan gelen işler sohbete de verilmez; kaç tanesinin tutulduğu söylenir. Kullanıcı böyle bir işin bildirimine dokunup sohbet açarsa, kartta gördüğü bildirim metni mesajıyla birlikte gider.
- Başkasının yazdığı metin okunduktan sonra dışarıya bir şey gönderen her araç onay ister. Adres, uzun numara ya da uzun cümle taşıyan internet araması da buna dahildir (`integrations/plugins/search.py`).

### Hesap, geçmiş ve ilişki

- **Anlamla ve kelimeyle arama tektir.** İş, olay, not, görev, belge, toplantı ve hafıza aynı listede birleşir (Reciprocal Rank Fusion). Model soruyu başka dillerdeki karşılığıyla birlikte verebilir; bu, ek model çağrısı değildir. Vermezse bu bilgisayardaki çeviri modeli soruyu `signals.search_languages` dillerine çevirir (en çok 3 saniye; olmazsa arama çevirisiz sürer). Aynı kanıt bir sohbette ikinci kez yazılmaz. Commit ve oturumlar yalnız kelimeyle aranır.
- **Toplamı model yapmaz.** `count_up`: harcama, süre, açık iş, toplantı sözü, garanti ve „o gün durum neydi“. Her cevap neyi kapsadığını ve neyi dışarıda bıraktığını söyler. Yalnız modelin okuduğu tutar ayrı toplanır.
- **Harcama, kesilen faturadır; yapılan ödeme değildir.** Bir fatura ancak fatura olduğu, kullanıcıya kesildiği ve tutarı kanıtlanırsa toplanır. Diğerleri nedeniyle ayrı sayılır: başkasına kesilmiş, alıcısı bilinmiyor, belki fatura değil, tutarı okunamadı, kopyaları farklı tutar söylüyor. Kullanıcı faturayı adıyla seçse de bu kural değişmez. Alıcıyı kullanıcı düzeltebilir.
- **Her kaydın kalıcı kimliği vardır.** Aramada aynı kaynağın iki kaydı, sözleri aynı olsa da iki sonuçtur; ikinci bir kaynağın yalnız tekrar ettiği kayıt birleşir ve kimliği korunur. Aynı numaralı iki fatura ancak göndereni aynıysa, gönderen bilinmiyorsa günü ve tutarı da aynıysa tek faturadır. SMS konuşması numarayla tanınır; rehberdeki ad yalnız etikettir.
- **İlişkinin dayanağı saklanır.** Dayanak kalkınca ilişki kalkar, başka dayanağı varsa kalır. Kullanıcının sözü değişmez. Numara tek başına yetmez; firma da uymalıdır, uymuyorsa yalnız öneridir.
- **Bilginin üç tarihi vardır:** söylendiği, öğrenildiği ve geçerliliğinin bittiği gün. Geç öğrenilen eski söz bugünkünün yerine geçmez, geçmişteki yerine yazılır.
- **Yarıda kalan dış işlem kendiliğinden tekrarlanmaz.** Başladığı bilinen ama sonucu bilinmeyen işlem için kullanıcıya sorulur.
- **Claude Code'a verilen iş** komuttan önce yazılır: veriliyor, çalışıyor, seni bekliyor, bitti, verilemedi, bilinmiyor. „Bitti“ doğrulandı demek değildir; commit ve değişen dosyalar kanıt olarak gösterilir, kontrol ettiğini kullanıcı söyler.

## Kaynaklar

„Sorunca“: yalnız kullanıcı sohbette sorduğunda, ilgili parçası, gizli bilgi süzgecinden geçerek.

| Kaynak | Nasıl okunur | Claude görür mü |
|---|---|---|
| İş maili | IMAP, salt okunur; imza, alıntı ve HTML ayıklanır, metin kalır (`signals/mailtext.py`) | Sorunca |
| Mail ekleri | Yazışma okunurken, her dosya bir kez, ayrı süreçte | Sorunca, yalnız metni |
| Proje günlükleri | Dosyadan, yalnız yeni satırlar | İzinli projelerin seçilen satırları |
| Claude Code ve Codex | Oturum dosyalarından, yalnız yeni kullanıcı mesajları | İzinli projelerde seçilenler, süzülerek |
| Claude Code hafıza notları | Klasör olarak dizinlenir (`Claude notes (proje)`), yalnız `folder_search` sorulunca | İzinli projelerin ve genel klasörün notları, süzülerek; her sohbete eklenmez |
| Git, GitHub, Herdr | Yerel komutlarla | İzinli projeler |
| Joplin, kişisel Odoo | Yerel veritabanından | İzinli defter ve projeler |
| Tarayıcı geçmişi | Yerel dosyadan | Hayır |
| Google Takvim | Gizli iCal adresi, salt okunur | Yalnız saat ve başlık; özel etkinlik „dolu“ |
| Birebir telefon yazışmaları | Telefonun bildirimlerinden, yerel modelle (`handset.duties`) | Sorunca |
| Belgeler | Kuralla; mektup ve faturada yerel modelle (`documents.folders`) | Sorunca |
| Toplantı notları | Yerel modelle, en yeni toplantıdan başlayarak (`meeting_texts.points_days`) | Sorunca |

## Model kullanımı

| Model | Nerede | İş | Sınır |
|---|---|---|---|
| Qwen3 4B Instruct | Bu bilgisayar | Yazışma ve satır okuma, kanıt ve dil denetimi | Günde 60 soru; bilgisayar boştayken ayrıca en çok 120 dakika |
| BGE-M3 | Bu bilgisayar | Benzer kayıtları bulma | Yalnız yeni metin |
| Hy-MT2 | Bu bilgisayar | Bildirim cümlesini Türkçeleştirme | Bildirim başına |
| Tesseract, Whisper | Bu bilgisayar | Görüntü ve ses okuma | Dosya başına 45 saniye, günde 40 dosya; ses yalnız istenince |
| Sonnet 5.6 | Anthropic | Saatli kontrol, sohbet | Günde 4 otomatik çağrı, çağrı başına 15.000 girdi tokenı |
| Haiku 5.5 | Anthropic | Aşağıdaki küçük işler | Günde 12 otomatik çağrı, çağrı başına 6.000 girdi tokenı |

Kendiliğinden Haiku çağırabilen yerler: 6 saatte bir **yeni Sentient sohbeti** varsa özeti (`memory/episodic.py`), gece 03.00'te **hafıza değiştiyse** en çok 4 çağrı (`memory/dreaming.py`), haftada bir kullanıcı profili (`evolution/service.py`), türü belirsiz bir kontrol önerisinin adı (`standardize_type`). Mail, not ve oturum için ayrı Haiku ya da Sonnet çağrısı yoktur.

Aylık 30 dolarlık sınır bütün çağrıları kapsar. Harcama defteri okunamazsa çağrı yapılmaz (`llm/limits.py`). Başka ücretli sağlayıcıya geçiş yoktur.

Günlük 4 Sonnet hakkının tamamı planlıdır: 09.00, 14.00 ve 19.00 kontrolleri ile günde en çok bir acil kontrol. Deneme kurulumları (`environment: test` ya da `dev`) aynı toplamdan sayılır ama canlının payına dokunamaz: `daily_test_automatic_calls` ve `monthly_test_usd` ayarları 0'dır, yani deneme kurulumu ücretli çağrı yapamaz. Bir deneme gerekirse bu iki ayar bilerek açılır; toplam sınır yine değişmez.

Yerel modelin günde 60 sorusunun 10'u bildirim denetimine, kalan 50'nin en az yarısı gündüze ayrılır (`signals/service.py`, `_allowed`). Böylece gece biriken eski kayıtlar gündüz gelen mailin sırasını tüketemez.

Bilgisayar 10 dakika kullanılmazsa yerel model bu 60 sorunun dışında günde en çok 120 dakika daha çalışır (`signals/idle.py`). Masaüstü yalnız „boşta“ ve „geri geldi“ der, tuşlar görülmez. Kullanıcı dönünce başlamış soru biter, yenisi başlamaz. Günlük süre yeniden başlatmayla sıfırlanmaz.

Sırada bekleyen mesaj sessizce silinmez; kaynağından silinen mesaj sıradan çıkar. Rapor her iş türünde kaç kaydın beklediğini, en eskisinin tarihini ve kaç günde biteceğini yazar. Mesajlarda sıra dönüşümlüdür: bir en yeni, bir en uzun bekleyen okunur.

### Bir istekte ne kadar yer var

Sonnet'in tek çağrıda okuyabileceği miktar 15.000 token (tahminle ölçülür). Bunun yaklaşık yarısı sabittir: talimatlar ve
araç tanımları. Kalan yer konuşmaya ve araç sonuçlarına aittir. Yer yetmeyince `agent/fit.py` model çağırmadan şu sırayla
yer açar; kayıtlı sohbet hiç değişmez:

1. Sonraki bir sonuçta aynen geçen kayıt bir kez gönderilir (her zaman).
2. Eski cevapların araç sonuçları, sonra en eski konuşma turları çıkar.
3. Bu cevabın en eski aramaları tek satıra iner. Yapılmış işlemler ayrı satırda durur ve „yeniden yapma“ diye işaretlidir.
4. Kalan sonuçlar yeri paylaşır; modelin henüz okumadıkları en az yarısını alır. Kısaltma kayıt kayıt yapılır, dosya, gün ve
   oturum bilgisi kalır, JSON bozulmaz, dış içerik işareti korunur (`agent/excerpt.py`).

Araçlar çalışmadan önce payını öğrenir (`ctx.result_limit`). Üst üste üç arama turu eski sonuçları dışarı ittiyse son çağrı
araçsız yapılır: araç tanımlarının yeri kanıtlara kalır, asistan eldekiyle cevap verir ve eksik kalanı söyler. Model kendi
bağlamı için „çok uzun“ derse istek bir kez küçültülüp yinelenir; araçlar yeniden çalışmaz.

| Başarısız sohbet (gerçek kayıt) | Eski tahmin | Yeni tahmin | Kaynaklı görünen kayıt, eski → yeni |
|---|---|---|---|
| 2. çağrı | 11.780 | 14.549 | 11 → 25 (89 içinden) |
| 3. çağrı | 14.884 | 14.388 | 15 → 17 (107 içinden) |
| 4. çağrı | 18.301, reddedildi | 14.484 | 23 → 22 (126 içinden) |

## Dışarı gitmeyenler

Tarayıcı geçmişi ve paylaşıma açılmamış projeler yerelde kalır. Dosyaların kendisi hiçbir zaman gönderilmez; yalnız metinleri gider. Görüntü önce bu bilgisayarda okunur; içinde gizli bilgi varsa ya da okunamıyorsa gönderilmez.

### Gizli bilgi süzgeci

Dışarıdaki bir modele giden her istek tek yerden geçer (`llm/provider.py` → `outgoing/screen.py`): sohbet, geçmiş konuşma, araç sonucu, belge metni, saatli kontrol, profil ve embedding. Süzgeç çalışmazsa ya da gizli bilgi dosyaları okunamazsa istek gönderilmez.

Gizlenenler: `worklog.secret_files` içindeki değerler, şifre ve doğrulama kodları (Türkçe, Almanca, İngilizce ipuçlarıyla), API anahtarları ve erişim anahtarları (gitleaks'in 216 kuralı, MIT), özel anahtarlar, bağlantı parolaları, çerez ve yetki başlıkları, giriş bağlantıları, geçerli IBAN ve kart numaraları. Kişi, firma, telefon, adres ve tarih kalır; işin anlaşılması için gerekir.

Yakalayamadıkları: yanında ipucu olmayan ve sıradan kelimelerden oluşan şifre; iki mesaja bölünmüş şifre; ipucu olmadan yazılmış, yalnız küçük harf ve rakamdan oluşan anahtar; yerel okumanın görüntüde göremediği yazı. Buluttan ses tanıma ve seslendirme kullanılırsa süzgeçten geçmez; şu an kapalıdır.

### Toplantı metinleri

Toplantı metinleri proje klasörlerinde adından bulunur (`meeting_texts.folder_names`, `meeting_texts.file_words`), kopyaları ayıklanır ve „Toplantılar“ sayfasında doğal dille aranır. Sonuçta tarih, müşteri, proje ve özgün dosya görünür. Hiçbir ses kaydı işlenmez, hiçbir ücretli model çağrılmaz.

Metinler yalnız kullanıcının sohbetteki sorusuyla dışarı çıkabilir. Kendiliğinden çıkmamaları dört ayrı şeye dayanır:

1. Dizin ayrı bir dosyadadır (`~/.sentient/private/meetings.db`). `folder_search`, `folder_read`, `worklog.related()`, iş günlüğü, saatli kontrol ve MCP yalnız ana veritabanını okur.
2. `meeting_texts.enabled` açıkken olağan klasör dizini toplantı metinlerini almaz; proje sonradan klasör olarak eklense de.
3. Embedding modeli bu bilgisayarda değilse metin gönderilmez, arama yalnız kelimeyle sürer.
4. Dizini sayfanın üç adresi, yerel modelle çalışan iş defteri ve ortak arama (`find.py`) okur. Başka bir kod okumaya başlarsa `tests/meeting_texts` kırmızı yanar.

Notlardan görev, söz, karar, değişen istek ve açık soru çıkarılır (`meeting_texts/points.py`). Model yalnız satır numarası, tür ve isim verir; metni o yazmaz. İsmin satırda ya da başlığında geçtiğini kod denetler. İsim yoksa görev kimseye yazılmaz, yalnız toplantının yanında görünür. Yalnız son 14 günün isimli görevleri deftere girer. Konuşma metinleri kimin konuştuğunu göstermediği için bu işte okunmaz.

Aramada notlar ve konuşma metinleri ayrı sıralanır. Aynı listede yarıştıklarında kısa notlar öne geçiyor, konuşma metni ilk 12'ye giremiyordu.

Sınır: `execute_code` aracı bu bilgisayarda kullanıcının yetkisiyle çalışır ve her çalıştırma ayrıca onay ister. Onaylanan bir betik her dosyayı okuyabilir. Toplantıdan bir parçayı sohbete elle yapıştırmak da onu Claude'a gönderir. Dizin yedeğe girmez; gerekirse dosyalardan yeniden kurulur.

### Belgeler

Ayarda adı verilen klasörlerdeki (`documents.folders`) faturalar, sözleşmeler, garantiler, mektuplar ve diğer dosyalar içeriğiyle tanınır. Dosyalar yerinde kalır.

1. **Kimlik:** dosya taşınır, yeniden adlandırılır ya da değişirse aynı belge olarak kalır; eski yerleri ve sürümleri görünür. Aynı içerik iki yerdeyse tek belge, iki yerdir. Değişmeyen dosya yeniden açılmaz. Okunamayan klasör hiçbir belgeyi „silinmiş“ yapmaz.
2. **Okuma:** PDF'in içinde elektronik fatura ya da sipariş verisi varsa (UBL, ZUGFeRD, Factur-X) tür, numara, tarih, gönderen, alıcı ve tutar oradan alınır; tahmin ve model gerekmez (`documents/einvoice.py`). Yoksa tür, tarih, fatura ve sipariş numarası, garanti süresi kuralla bulunur. Mektup, fatura ve sözleşmede gönderen, tutar, yapılacak iş ve son gün bu bilgisayardaki modele sorulur; cevabın dayandığı sözler belgede yoksa bilgi atılır. Yasal garanti gibi belgede yazmayan süre uydurulmaz. Sorular günlük 60 soru sınırının içindedir.
3. **Saklanmayan:** adından ya da içeriğinden parola dosyası, kimlik, pasaport, ehliyet olduğu anlaşılan dosyanın metni hiç tutulmaz. Kullanıcı dosyayı açabilir, modele yalnız adı görünür.
4. **Bağlar:** aynı numarayı taşıyan belgeler kendiliğinden bağlanır. Başka dosyada aynı sözler „aynı metin“, en az yüzde 80 ortaklık „neredeyse aynı“ diye ayrılır; birebir kopya ise tek belgedir. Göndereni ya da alıcısı müşterinin kendisi olan belge o projeye kesin bağlanır, yalnız adını anan öneri olur. Yalnız adı benzeyen kişi ya da kurum öneri olarak durur. Kaldırılan bağ geçmişte kalır ve kendiliğinden geri gelmez.
5. **İş defteri:** son günü gelecekte olan iş „Açık işler“e düşer. Eski belge bildirim üretmez.
6. **Taşıma:** önce liste çıkar, hiçbir dosya değişmez. Onaydan sonra taşınır; üzerine yazılmaz, silinmez. Arada değişen dosya yerinde kalır. Liste tek istekle geri alınır.
7. **Telefondan:** paylaş menüsünden KDE Connect ile gönderilen dosya İndirilenler'e düşer, öncelikle okunur ve ne olduğu bildirilir.

### Dosyaların yeri: telefon, bilgisayar, Google Drive (karar, 02.01.2027)

Google Drive merkezi bulut arşividir. Telefon ve bilgisayar kendi dosyalarını tutar; Sentient hepsini tanır ama hiçbirini gereksiz yere kopyalamaz.

1. **Yerinde okuma:** `documents.phone` açıkken telefondaki dosyalar KDE Connect üzerinden, `documents.drive` açıkken Drive'dakiler hazır program [rclone](https://rclone.org/drive/) ile listelenir. Yeni dosya bir kez geçici klasöre alınır, okunur ve silinir. Burada yalnız yazısı, bilgileri, bağları ve resmin küçük önizlemesi kalır. Değişmeyen dosya yeniden alınmaz.
2. **Tek kayıt:** aynı içerik telefonda, bilgisayarda ve Drive'da duruyorsa tek belgedir, bütün yerleri görünür. Bir yerden silinmesi yalnız o yeri düşürür, hiçbir yerde dosya silmez.
3. **Ulaşılamayan kaynak boş sayılmaz:** kayıtlar kalır, arama cevabı hangi kaynağın eksik olduğunu ve son görülme zamanını söyler (`may_be_missing`). 20'den çok dosya bilinirken boş görünen kaynak da boş kabul edilmez.
4. **Dört ayrı izin (`documents.rules`):** `read` (listelenir), `index` (okunur ve aranır), `to_google` (arşive kopyalanır), `to_claude` (soru sorulunca sözleri dış modele gidebilir). Uyan son kural geçerlidir. `to_google` varsayılan olarak hayırdır.
5. **Arşiv (`documents.archive`, varsayılan kapalı):** yalnız kuralın izin verdiği, okunmuş ve şüphesiz dosya gider. Okunmamış, yazısı az, şifre ya da kimlik içeren dosya, bir projeye bağlı belge ve kâğıt fotoğrafı olmayan resim gitmez. Yalnız bu bilgisayardaki dosyalar arşivlenir; telefondan doğrudan Drive'a gönderme yoktur. Yeni sürüm gelince eskisi „older versions“ altına alınır. Google'daki kopya orada değiştirilmişse üzerine yazılmaz, bildirilir.
6. **Arşiv yedek değildir:** yanlış değişen dosya da arşive gider; Google hesabı kaybolursa arşiv de gider. Yedek ayrı durur.

Kod projeleri (içinde `.git`, `package.json` gibi bir dosya olan klasörler) ve toplantı metinleri bu bölüme girmez.

### Fotoğraflar

Fotoğraf ve ekran görüntüsü ayrı bir arama değildir, belgedir. `photos.folders` altındaki resimler belge altyapısından geçer (`documents`), bu yüzden sohbet, görev, ortak arama, garanti hesabı ve ilişkiler onları da görür.

1. **Ne olduğu:** hazır program [rclip](https://github.com/yurijmikhalevich/rclip) her yeni resmi bir türe ayırır (kâğıt, ekran, sohbet, kişi, yer ...). Kâğıtlar önce okunur. Tür tahmindir, doğruluğu kullanıcı tarafından puanlanmadı.
2. **Yazısı:** bu bilgisayarda okunur (tesseract). Yan tutulmuş telefon fotoğrafı önce düzeltilir: 40 gerçek kâğıt fotoğrafında bu yapılmadan 17'si hiç okunamıyordu, sonra hepsi okundu. Fatura, tarih, garanti, seri numarası kuralla çıkarılır. Yerel model yalnız başlığı türünü kesin söyleyen resmi, en son sırada okur.
3. **Gün, yer, kopya:** gün fotoğraf makinesinden, yoksa addan, yoksa dosyadan gelir. Yer koordinattır ve yalnız bu bilgisayarda süzmede kullanılır; WhatsApp yeri sildiği için az resimde vardır. Küçültülmüş kopya `same_picture` bağı alır: genel görünüm, her küçük bölge ve üstündeki yazı uymalıdır. Birebir kopya zaten tek belgedir.
4. **Bakmak:** `about_picture` tek bir resmi Ollama'daki küçük modele sorar (`photos.eyes`, günde en çok 60). Sözü „görünen“dir, kanıt değildir.
5. **Telefondaki resimler:** telefonda kalır, bilgisayara kopyalanmaz. Yeni resim bir kez okunur, burada yalnız 896 piksellik önizlemesi kalır (`documents.phone`). WhatsApp'ın kendi klasörü listede değildir, çünkü grup resimlerini de içerir.

Resmin kendisi ve yeri hiçbir dış modele gitmez. Üstündeki yazı, diğer belgeler gibi, yalnız kullanıcı sorunca ve süzgeçten geçerek gider. Kimlik ve şifre resimleri dışarıda kalır: rclip kimlik derse, adı ya da kısa yazısı bunu söylerse hiçbir şey saklanmaz. rclip'in henüz bakmadığı yeni fotoğraf en çok üç gün okunmadan bekler. Saatli kontrol resimlere bakmaz.

Eksik: kişi tanıma yoktur; yer adı koordinattan üretilmez; 10 kelimeden az yazı gürültü sayılır ve aranmaz. Google Fotoğraflar bağlı değildir, çünkü Google hiçbir programa bütün kütüphanede arama izni vermez.

Ölçüm (02.01.2027): insanların Türkçe tarif ettiği 1.000 açık fotoğrafta, 120 soruda doğru fotoğraf ilk beşte: rclip ve yerel çeviri yüzde 87,5, çevirisiz rclip yüzde 14. Kopya eşiği açık fotoğraflardan ve ekran görüntülerinden üretilen 750 kopyayla ayarlandı. Kullanıcının kendi fotoğraflarındaki doğruluğu kullanıcı puanlamadı.

### Telefon bildirimleri ve cevapsız aramalar

Telefonun bildirimleri KDE Connect üzerinden okunur ve „Telefon“ sayfasında görünür (`handset` ayarları). Kayıt toplantı metinleri gibi ayrı bir dosyadadır (`~/.sentient/private/phone.db`), yedeğe girmez ve 90 gün sonra silinir. Saatli kontrol ve MCP bu dosyayı okumaz, sohbet yalnız sorunca ortak aramayla okur; telefona hiçbir şey yazılmaz. `handset.duties` açıkken birebir yazışmaları yalnız yerel model okur. Gruplar okunmaz.

- **İzin listesi:** Uygulama, bildirimin kimliğindeki paket adından tanınır. Listede olmayan uygulamanın başlığı ve metni hiç istenmez.
- **Eleme:** Kod, şifre, giriş bağlantısı, banka ya da ödeme bilgisi içeren ve buna benzeyen mesaj kaydedilmeden tümüyle atılır, yalnız sayısı tutulur. Şifre sorusundan sonraki kısa cevap da atılır. Kalan mesajda telefon numarası, adres ve bağlantı yolu gizlenir. Kural bilerek geniştir: sıradan bir mesaj da elenebilir.
- **Mükerrer:** WhatsApp aynı bildirimi günceller. Yalnız yeni eklenen mesaj kaydedilir; yeniden bağlanma ve yeniden başlatma tekrar üretmez.
- **SMS geçmişi (`handset.sms_app`, varsayılan kapalı):** KDE Connect'in konuşma arayüzünden telefonun kendi deposu okunur: kullanıcının yazdıkları ve kopuklukta kaçanlar da gelir. Aynı eleme uygulanır, bildirimle gelen mesaj ikinci kez yazılmaz. İlk açılıştan önceki mesajlar yalnız aranır, iş ya da bildirim üretmez. Aynı adı taşıyan iki kişiden birinin bildirimi, kimden geldiği telefonun deposundan anlaşılana kadar ayrı durur. WhatsApp ve RCS bu depoda yoktur; RCS'in tek yolu bildirimdir.
- **WhatsApp bağlı cihazı (`handset.whatsapp`, varsayılan kapalı):** Sentient, WhatsApp Web gibi bağlanan ve yalnız dinleyen bir cihaz olur (`handset/linked.py`, neonize; `whatsapp` eki kurulu olmalıdır). Birebir yazışmaların iki tarafı da, sohbet telefonda açıkken bile anında gelir. Grup, durum ve kanal bellekte atılır; kalan mesaj SMS ile aynı elemeden geçer. Mesaj göndermez, okundu işareti koymaz, resim indirmez, ağda kapı açmaz. Bağlanma „Telefon“ sayfasındaki kodu okutmaktır; önceki günlerin mesajları yalnız istenirse alınır ve iş üretmez. Bağlantı anahtarı `~/.sentient/whatsapp-reader` klasöründedir ve yedeğe girmez. WhatsApp bağlantıyı kapatır ya da engellerse kendiliğinden yeniden denenmez. Resmî bir yol değildir, WhatsApp numarayı kısıtlayabilir. „Kendine mesaj“ sohbetinde cevap yazan WhatsApp kanalından ayrıdır.
- **Cevapsız arama:** Yalnız telefon sonraki aramanın açıldığını bildirirse kendiliğinden kapanır. Kurulu KDE Connect 26.12 bunu bildirmez; `talking` ve `callEnded` sinyalleri sonraki sürümde gelir, kod hazırdır. Telefonun çalıp cevapsız bilgisinin gelmemesi konuşma sayılmaz. Arayanın sonradan yazması gösterilir ama aramayı kapatmaz.
- **İş çıkarma:** WhatsApp bağlı cihaz olarak okunmuyorsa kullanıcının cevapları görünmez ve hiçbir iş kesin sayılmaz: bildirim „cevap verdiysen ben göremiyorum“ der, konuşma sürüyorsa hiç söylenmez, 14 gün sonra kendiliğinden düşer. Başka kaynaktaki benzer iş yalnız yanında anılır, birleştirilmez.
- **Kopukluk:** Telefona ulaşılamayan ve bilgisayarın kapalı ya da uykuda olduğu aralıklar listelenir. Aralık bitince yalnız telefonda hâlâ duran bildirimler gelir. Arada okunan ya da silinenler kaybolur ve sayıları bilinemez.

Sınır: KDE Connect kullanıcının başlattığı aramaları bilgisayarda duyurmaz. Geri dönüş „Geri aradım“ düğmesiyle kapanır.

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

Bilgisayara ulaşılamadığında sayfa açılır, yazılan mesaj telefonda bekler ve bağlantı gelince bir kez gider (`desktop/public/sw.js`, `lib/offline.ts`). Tarayıcı bunu yalnız HTTPS'te ya da aynı bilgisayarda çalıştırır; telefonda HTTPS kararını bekler. HTTPS olmadan da açık duran sayfa mesajı saklar.

Bildirime dokununca:

- Normal sohbet açılır. Aynı bildirim sonra hep aynı sohbete götürür.
- Mailden çıkan bildirimin kartında „Maili göster“ vardır; modelin okuduğu metnin aynısını gösterir.
- Eski özel sohbetlerin kayıtları `private_talks` tablosunda durur, yeni kayıt yazılmaz.

## Bilgisayar açılınca

Servis masaüstü oturumu açılmadan başlar (`loginctl enable-linger`, `default.target`). Otomatik giriş yoktur. Şifre kasası oturum açılana kadar kilitlidir: telefon sayfası, bildirimler, yerel model ve arama çalışır, Claude cevap vermez ve bunu söyler. Oturum açılınca servis kasayı kendiliğinden bulur (`secrets.py`). KDE Connect'e dayanan işler de oturum ister.

## Yedek

Her gün bir yedek alınır. Yedek, boş bir klasöre geri yüklenip sınanmadan sayılmaz (`backup/service.py`).

| Kayıp | Ne kurtarır | Ne kaybolur |
|---|---|---|
| Yanlış silme, bozuk güncelleme | Aynı diskteki günlük yedek | En çok bir gün |
| Disk ya da bilgisayar | Telefondaki şifreli kopya (`telefona-yedek`; hazır, **henüz kapalı**) | Son kopyadan sonrası |
| Parola | Yok | Telefondaki kopya açılamaz; parola bilgisayar dışında da durmalıdır |

Anahtarlar, toplantı dizini ve telefon kayıtları yedekte yoktur. Anahtarlar yeniden girilir, toplantı dizini dosyalardan yeniden kurulur, telefon kayıtları geri gelmez.

## Bozulunca ne olur

| Durum | Sonuç |
|---|---|
| Bir kaynak okunamaz | O kaynağın işleri olduğu gibi kalır, raporda `unread_sources` artar |
| Yerel model kapalı | Yeni mesajlar sırada bekler, model açılınca kaldığı yerden sürer |
| Yerel model bozuk cevap verir | Hiçbir sonuç çıkarılmaz, sonra yeniden sorulur |
| Çevirmen kapalı | Türkçe kurulamayan bildirim gönderilmez. Çevirmen ya da yerel model kapalıysa, günün soru hakkı bittiyse deneme sayılmaz: bildirim bekler, saatte bir yeniden sorulur. Cümlenin kendisi uymuyorsa en çok 3 kez denenir |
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
| Yazışmadan iş çıkarma | Prova: 12 uydurma yazışmanın 12'si yerel modelle doğru okundu; gerçek yazışma henüz yok |
| Toplantı notundan iş çıkarma | Prova: uydurma notlarda 14 maddenin 14'ü bulundu (12'sinin türü doğru), hiçbiri yanlışlıkla kullanıcıya yazılmadı. Gerçek notlardan 140 satırda karar başlığı altındaki 8 satırın 8'i, görev başlığı altındaki 6 satırın 3'ü yakalandı; görev başlığı altındaki satır artık „değişen istek“ sayılmıyor (13 zor uydurma satırda 11'den 13'e); gerçek notlarda yeniden ölçülmedi |
| Kullanıcıyı tanıyan sohbet | Prova: canlı verinin kopyasında 8 soru için bağlam ve araçlar kuruldu, istek 5.300–6.800 token (önce 4.739). Yeni ayarla Claude'dan gerçek cevap henüz alınmadı |
| Uzun sohbetin sınıra sığması | Prova: reddedilen gerçek sohbet, kayıtlı araç çağrılarıyla yeniden oynatıldı; dört çağrının dördü 15.000'in altında ve cevapla bitti. Dokuz uydurma senaryo da sığdı. Claude'dan gerçek cevap henüz alınmadı |
| Claude Code notlarında arama | Canlı dizinde 86 not; kopyada altı aramadan üçünde doğru not ilk sırada, izinli olmayan projenin notu hiç çıkmadı |
| Kullanıcı modeli | Canlı: 31.12.2026'da 7, 01.01.2027'de 9 Haiku çağrısı hatasız bitti. Onaylı 25 çağrının kalanı 02.01.2027'de, saat 12.30'da |
| Görevin kayıt kimliğiyle izlenmesi | Canlı: 15 Odoo görevi eski anahtardan `odoo:<veritabanı>:<kayıt>` anahtarına taşındı, hepsi açık kaldı. Bağlı bildirim ve puanın taşınması testte; canlıda öyle bir satır yoktu |
| Joplin yapılacakları ve Joplin'in kendi görüntü metni | Test; canlıda 25 notun hiçbiri yapılacak değil |
| SMS geçmişi | Test, uydurma KDE Connect ile. 01.01.2027'de canlıda açıldı: son 90 günün 23 mesajının tamamı okundu (telefondan bağımsız sayımla aynı), 9'u elendi, 14'ü saklandı; yeni iş ya da bildirim çıkmadı |
| Elektronik fatura ve sipariş verisi | Gerçek dosyalarda, yazmadan: 149 PDF'in 40'ında bulundu, 40'ında gönderen, alıcı, tutar ve tarih okundu; kuralın 2 yanlış tarihi ve 4 türü düzeldi |
| Terminal | Canlı ayarlarla çalıştırıldı: belge bulma, servis teşhisi, Claude Code oturumuna görev iletip sonucunu okuma. Onayı betik verdi; telefondan gerçek onay henüz görülmedi |
| Oturum açılmadan başlama | Prova: kasasız ve ekransız bir ortamda 2 saniyede açıldı; gerçek yeniden başlatma yapılmadı |
| Çalışma başlangıcı bildirimi | Prova |
| Hafıza kayıtlarını karşılaştırma, kararın uygulandığını izleme | Prova |
| „Açık işler“ sayfası | Canlı. 393 piksel genişlikte uydurma işlerle dokunarak denendi; gerçek telefonda henüz denenmedi |
| Kodlama oturumu bitince haber | Prova, Herdr'in yerine geçen bir betikle: bitti, cevap bekliyor, hiç başlamadı, durduruldu ve Sentient yeniden başladı durumları. Gerçek bir oturumla henüz görülmedi |
| İkinci posta hesabı (`signals.more_mail_accounts`) | Prova, uydurma iki hesapla; bağlı ikinci hesap yok |
| ChatGPT dışa aktarımında arama (`worklog.chatgpt_export`) | Prova: 3.000 uydurma sohbette 3 saniye; gerçek dosya yok, sohbete açılması ayrıca `worklog.chatgpt_shared` ister |
| Saatli kontrolün önerisi | Canlıda bir öneri üretildi, değeri %62 bulunduğu için (sınır %70) gönderilmedi; gönderilen bir öneri henüz yok |
| Gece bakımı | Canlıda hatasız bitti (4 kayıt baktı); birleştirme ve çelişki çözme prova: uydurma kayıtlarla, yerel modelle (31.12.2026) |
| Haftalık profil | `evolution.profile_own_words` açıkken kayıtlar kelimesi kelimesine yazılır, model çağrılmaz. Testle doğrulandı; canlıdaki ilk çalışması 06.01.2027 akşamı |
| Tailscale üzerinden erişim ve kodla giriş | Canlı; gerçek telefon 31.12.2026 16.54'te, sayfadan istenen kodla mobil veri üzerinden bağlandı |
| Tek sohbet, bütün kaynaklarda arama ve bildirimin arkasındaki maili okuma | Test, uydurma Türkçe, Almanca ve İngilizce maillerle; Claude'dan gerçek cevap henüz alınmadı |
| Gizli bilgi süzgeci | Test; 48.000 harfte 0,06 saniye |
| Mail gövdesinin korunması | Test, üç dilde uydurma maillerle |
| Onay, görev, hatırlatma ve „cevabın hazır“ bildirimi | Test: telefon kopunca iş sürüyor, onay bildirim olarak bekliyor, sonuç haber veriliyor. Hatırlatma canlıda ntfy'a ulaştı (31.12.2026); gerçek bir onay ve görev henüz görülmedi |
| Komut ve betiklerden gizlenen klasörler | Canlı hesapta ölçüldü (31.12.2026): 22 klasör boş, 4 dosya ve 133 toplantı metni 0 bayt göründü; Git, servisler ve Herdr çalıştı |
| Toplantı metinlerinde arama | Canlı; 127 metin, 2.536 bölüm. Özetlerden alınan 40 başlığın 39'unda doğru toplantı ilk sırada. Konuşma metninin kendisi: 120 başlıkta ilk 12'ye girme %52'den %83'e, ilk 3'e girme %18'den %57'ye çıktı (kopyada). Canlıda aynı 40 başlığın 31'inde ilk 12'de, önce 19 |
| Telefon ekranı | Uydurma verili kopyada, 393 piksel genişlikte 34 sayfa gezildi; hata, yana kayma ve dışarı istek yok. Gerçek telefonda yalnız bağlantı görüldü, sayfalar tek tek denenmedi |
| Kullanıcı cevabından öğrenme | Prova, uydurma puanla 12 gün ileri: „Gereksiz“ ve „Zaten biliyorum“ denen iş yeniden söylenmedi, puansız olan 8. gün yeniden söylendi |
| Ortak yerel arama, son bakıştan beri yenilikler, kaldığım yer | Canlı. Hızlı kaynaklar 0,2–0,3 saniye, mail yaklaşık 3, kod oturumları 7. Kelimesi geçmeyen sonuç „yalnız anlamca yakın“ diye ayrılır |
| Mesajın bir kez çalışması, bağlantı yokken beklemesi | Prova: telefon boyutunda tarayıcı, durdurulup açılan motor ve taklit model; mesaj bir kez ulaştı. Gerçek telefonda henüz görülmedi |
| Silinen ya da düzeltilen bilginin yeniden öğrenilmemesi | Test; canlı verinin kopyasında silinen kaydın izi kaldı |
| Kaynakların görülme durumu (`my_sources`) | Kopyada çalıştı; canlı sohbette henüz sorulmadı |
| „Sana söylemediklerim“ listesi | Test, ekranı uydurma işlerle; canlıdaki ilk liste haftanın ilk uygun bakışında |
| Toplantıdan kalanların tek bildirimi | Test; son üç günün okunmuş gerçek toplantısında görülecek |
| Erişim, anlama ve fayda ölçüsü (`sentient report`) | Canlı: son bakışta 117 kaydın 117'si okundu. Anlama ve fayda için kullanıcı cevabı 0, başarı sayılmaz |
| Günlük yedek ve geri yükleme | Canlı: gerçek iki yedek boş klasöre geri yüklendi, içerik aynı, kopuk ilişki yok |
| Yedeğin telefona gitmesi | Prova: gerçek yedek şifrelendi, telefonun yerine geçen klasörden geri okunup yüklendi. Gerçek telefona yalnız küçük bir deneme dosyası gidip geldi |
| Bilgisayar boştayken ek çalışma | Canlı; 01.01.2027 03.06'da kendiliğinden başladı, 7,9 dakikada 13 soru |
| Word, Excel, PDF ve sunu hazırlama | Prova, uydurma belgelerle; „12,50“ ve „12,50 €“ artık doğru okunuyor |
| Bağlantı yokken açılan sayfa | Prova, telefon boyutunda tarayıcıyla; gerçek telefonda HTTPS olmadan çalışmaz |
| Claude.ai dışa aktarımında arama | Prova, uydurma arşivle; gerçek dosya yok |
| Silinen bilginin geri gelmemesi, aynı işin iki kaynakta görülmesi, yanlış kapatmayı geri alma | Test |
| Türkçe, İngilizce ve Almanca görüntü okuma | Paketler 31.12.2026'da kuruldu, örnek görüntüler okundu (Almancada bir harf yanlış); gerçek bir ekte henüz görülmedi |

| Hesaplar ve geçmişe dönük soru (`count_up`) | Prova: gerçek verinin kopyasında altısı da çalıştı. 01.01.2027 sayımı: fatura sanılan 67 belgenin 35'ini yalnız metindeki bir kelime fatura gösteriyor (görüntü, tablo, saat çizelgesi). Kalan 32'den yerel model okuyunca 24'ü başkasına kesilmiş çıktı, 5'inin alıcısı bilinmiyor, 2'si kopya, 1'i kullanıcının |
| Soruyu yerel modelin çevirmesi | Prova: gerçek verinin kopyasında, kayıt kimliğiyle ölçüldü (91 soru, ilk 5'te bulma). Çevirisiz / yerel çeviri / hazır çeviri: Türkçe %66 / %67 / %73, İngilizce %42 / %60 / %73, Almanca %23 / %49 / %73. Hazır çeviri canlıda yoktur, yalnız üst sınırdır; sorular modelle yazıldığı için sonuç iyimserdir |
| Yarıda kalan dış işlem | Test: eski kod aynı maili iki kez gönderiyordu, yeni kod onay bekliyor |
| Claude Code'a verilen işin kalıcı kaydı | Test; canlıda henüz iş verilmedi |
| Günlük hayat senaryoları (`sentient bench assistant`) | Uydurma veri: 16/16; model cevabı değil, araçların verdiği bilgi ölçülür |

### Bilinen zayıflıklar

- Yerel kanıt denetimi küçük bir modeldir. Doğru bir iddiayı eleyebilir, „gönder“ ile „gönderildi“ ayrımını her zaman yapamaz.
- Bir cevap yarıda kesilirse sayılmaz, daha sonra yeniden sorulur.
- Sonnet, bir kez yapılacak işi ya da başkasının isteğini „kural“ sanabilir. 31.12.2026'da 10 kaydın 2'si böyleydi; talimat düzeltildi, sonucu sonraki kontrolde görülecek.
- Arayüz çevirisi sözlükten gelir (`desktop/src/i18n/tr.json`); sözlükte olmayan metin İngilizce kalır.
- HTTPS olmadığı için telefonda mikrofon ve kamera çalışmaz (bilerek ertelendi).
- Hafıza kaydının projesi, o sırada değişen dosyalardan ve anılan projeden anlaşılır. İkisi de yoksa oturumun klasörü kullanılır ve yanlış olabilir.
- Bir projeden öğrenilen kural yalnız o projenin sohbetine girer. Kapsam cümlede geçen proje adından anlaşılır; adı yazmayan cümle her yerde geçerli sayılır.
- Telefon kopyası açılana kadar yedek aynı disktedir: yanlış silmeye karşı korur, disk bozulmasına karşı korumaz.
- Arayüz gezisinde açılmayan ileri ayarların bazı açıklamaları İngilizce kalabilir.
- Aile, cihaz ve kişisel zevk bilgisi günlüklerde yoktur; kullanıcı söylemedikçe bilinmez.
- Toplantı konuşmalarının aranması hâlâ kusurlu: küçük parça, başlık ve tarih eklemek ölçümde iyileştirmedi. Yeniden sıralayan model denenmedi; bu işlemcide arama başına 10–25 saniye ekler (tahmin, aynı boydaki modelin hızından).

### Bilerek kapalı olanlar

Her mesajdan sonra hafıza çıkarma, mail başına model çağrısı, otomatik sohbet başlığı, beceri denetimi, Sentient'in kendi mail ve takvim bağlantıları, eski takip mekanizması (`followups`) ve sabah özeti. Son ikisi defter ve saatli kontrolle aynı işi yapardı.

### Sonraki aşama

[YOL_HARITASI.md](YOL_HARITASI.md). Toplantı ses kayıtları bağlı değildir.
