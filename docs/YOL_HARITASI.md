# Yol haritası

Durum: 01.01.2027. Yapılanların ayrıntısı ve doğrulama basamakları [KISISEL_ASISTAN.md](KISISEL_ASISTAN.md) içindedir. Burada süren, bekleyen ve ertelenen işler gerekçesiyle durur.

İlk geliştirme aşaması 01.01.2027'de kapandı. Aşağıda açık kalanlar üç ayrı türdür: kullanıcının yapacağı adımlar, kendi zamanında görülecek işler ve gerçek kullanımda henüz doğrulanmamış özellikler. Hiçbiri sonraki aşamanın şartı değildir.

## Kullanıcının yapacağı adımlar

1. Telefonda KDE Connect'e bildirim erişimi vermek. Verilmeden WhatsApp okunamaz. 01.01.2027'de telefona bir deneme bildirimi gönderildi; KDE Connect, bizim uygulama süzgecimizden önce de sıfır bildirim gösterdi.
2. Telefon yedeğini açmak: `telefona-yedek --parola`, parolayı bilgisayar dışında da saklamak, sonra `systemctl --user enable --now telefona-yedek.timer`.
3. HTTPS kararı (aşağıda).
4. İsterse ChatGPT ve Claude.ai dışa aktarımlarını indirmek. Arama yerelde kalır; sohbete açılması ayrı izindir.
5. Gmail hesabının bağlanıp bağlanmayacağı.
6. Bilgisayarı uygun bir zamanda yeniden başlatmak; oturum açılmadan başlamayı ancak bu doğrular.
7. Gerçek telefonda bir kez belge istemek, görev açmak ve komut onaylamak.
8. Gelen bildirimleri puanlamak. Puan yokken fayda ölçülemez, başarı sayılmaz.
9. Anthropic API anahtarını yenilemek.
10. Telefonda KDE Connect'i açık tutmak ve ona dosya izni vermek: yeni fotoğraflar ancak telefon erişilebilirken okunur.
11. Google Drive'ı bağlamak: kendi Google projesinde bir istemci açmak ve onu „In production“ durumuna almak. „Testing“ durumunda bağlantı 7 günde bir kopar.

## Bir izin ya da karar bekleyenler

| İş | Hazır olan | Eksik olan |
|---|---|---|
| Google Drive'ı okumak | Yerinde okuma, tek kayıt, dört izin; gerçek rclone ve yerel bir klasörle denendi | Hesabın bağlanması (11. adım); gerçek Drive'da denenmedi |
| Google Drive'a arşiv | Kural, eleme, sürüm, çakışma ve geri kontrol; kapalı | Hangi klasörlerin gideceği, önizlemeden sonra onay |
| NotebookLM | Hazır araçlar incelendi | Google'a veri göndermek ayrı karar; kalite ve hız ancak oturum açılınca ölçülür |
| Dosya taşıma ve adlandırma | Önizleme, geri alma | Her liste için ayrı onay |
| Yedeğin ikinci yeri | `telefona-yedek`: şifreli kopya, geri okuma ve deneme geri yüklemesi; zamanlayıcı hazır ve kapalı | Parola ve açılması (2. adım) |
| Gmail | İkinci posta hesabı kodu, uydurma iki hesapla denendi | Hesabın bağlanması |
| ChatGPT ve Claude.ai geçmişi | Dışa aktarılan dosyada yerel arama, uydurma arşivlerle denendi | Dosyaların kendisi; sohbete açılması ayrı izin |
| WhatsApp ve cevapsız arama | Okuma, süzme ve iş çıkarma; gruplar kapalı | Telefonda KDE Connect'in bildirim izni |
| Gizli bağlantı (HTTPS) | Bağlantısız açılan sayfa (servis işçisi) yazıldı, bu bilgisayarda denendi; telefonda ancak HTTPS ile çalışır | Tailscale'de sertifikanın açılması |

## Süren işler

- **Profil öğrenme:** 25 çağrının 16'sı bitti, kalanı 02.01.2027'de saat 12.30'da.
- **Haftalık profil:** canlıdaki ilk çalışması 06.01.2027 akşamı.
- **Gece bakımı:** canlıda hatasız bitti; gerçek bir birleştirme henüz görülmedi.
- **Oturum açılmadan başlama:** kasasız ve ekransız ortamda denendi, gerçek yeniden başlatma yapılmadı.
- **Yerel modelin birikimi:** 01.01.2027'de 173 toplantı, 159 sohbet ve 10 hafıza kaydı sırada. Ek çalışmayla 1–2 gün, onsuz 5–8 gün (hesap).
- **Görev takibi:** plan, onay ve sonuç bildirimi testte; gerçek bir görev henüz görülmedi.
- **Windows envanteri:** bağlantı yok. Telefonun ve bu bilgisayarın fotoğraf ve video sayımı 01.01.2027'de yapıldı.
- **Belgelerin okunması:** canlıda açık. Bilgisayar kullanılırken her turda az sayıda dosya okunur, boşta hızlanır.

- **Belgelerin yakından okunması:** yerel modelin belge sırası 01.01.2027'de günlük sınır dolduğu için henüz başlamadı; `sentient report` artık belge kuyruğunu da gösterir.
- **Değerlendirme:** `sentient bench assistant` uydurma bir hayatla 16 senaryoyu ücretsiz sınar, `--live` gerçek kullanımı sayar. Sonnet'in cevapları ölçülmedi; `--model` ücretlidir ve onay ister.

## Gerçek kullanımda henüz doğrulanmayanlar

Kod ve testleri var, gerçek olayla görülmedi. Her satırın hangi basamakta olduğu [doğrulama tablosunda](KISISEL_ASISTAN.md#doğrulama-durumu) durur.

- Telefondan gerçek onay, görev, belge isteme ve bağlantı koptuktan sonra mesajın bir kez gitmesi.
- Gerçek WhatsApp, SMS ve cevapsız arama; gerçek bir kodlama oturumunun bitiş haberi.
- Gerçek takvimdeki ilk toplantıya hazırlık, toplantıdan kalanların tek bildirimi.
- Gece bakımında gerçek bir birleştirme; yenilenen sohbetin Claude'dan uzun bir cevabı.
- Yedeğin gerçek telefona gitmesi ve oradan geri yüklenmesi.
- Anlama ve fayda ölçüsü: kullanıcı cevabı henüz 0.

## Yerel modelin günlük sınırı (karar, 01.01.2027)

60 soru her zaman için kalır. Bilgisayar 10 dakika kullanılmazsa günde en çok 120 dakika ek çalışma olur; kullanıcı dönünce yeni soru başlamaz, yeniden başlatma süreyi sıfırlamaz. Canlıda ilk gece 7,9 dakikada 13 soru işlendi. Boşta olma bilgisini masaüstü verir (`ext_idle_notifier_v1`); tuşlar görülmez. Sabit sayıyı yükseltmek, işlemci süresi bütçesi ve yüke göre değişen sınır elendi: üçü de kullanıcı çalışırken bilgisayarı yaklaşık 1,6 kat yavaşlatıyordu.

## Telefondan gönderme: HTTPS ve ntfy

- **Yapılan:** mesajın kimliği telefonda oluşur, motor aynı mesajı bir kez çalıştırır, açık sayfa bağlantı gelene kadar mesajı saklar. Geç ulaşan mesaj yeniden onay ister.
- **Eksik:** sayfa kapalıyken ve bilgisayara ulaşılamıyorken telefonda yeniden açılamaz. Bunu çözen servis işçisi yazıldı ama [yalnız güvenli bağlantıda](https://developer.mozilla.org/en-US/docs/Web/API/Service_Worker_API) çalışır. Mikrofon da aynı şeyi ister.
- **HTTPS (önerilen):** Tailscale sertifikası yeni uygulama ya da sunucu istemez, ağ dışına kapı açmaz. Bedeli: [bilgisayarın ve ağın adı herkese açık bir sertifika listesinde görünür](https://tailscale.com/kb/1153/enabling-https). Ad kişisel bilgi içeriyorsa önce değiştirilmelidir.
- **ntfy ile paylaşma:** Android'in paylaş menüsü [destekleniyor](https://docs.ntfy.sh/subscribe/phone/). ntfy sunucusu da aynı bilgisayarda olduğu için bilgisayar kapalıyken bir şey kazandırmaz; gelen mesajın komut sayılması ayrıca bir yetki kapısı ister. Bu yüzden ikinci sırada.
- **Ayrı mobil uygulama:** gerekçesi yok; yukarıdaki ikisi yetiyor.

## Ekran yongası (ölçüm, 01.01.2027)

Aynı uydurma metin (2.215 token girdi, 60 token çıktı), Qwen3 4B:

| | Süre | İşlemci | En yüksek ısı | Masaüstü çizimi (glxgears) |
|---|---|---|---|---|
| Boşta | – | %22 | 62 °C | 13.913 kare/sn |
| Ekran yongası | 8,0 sn | %20 | 66 °C | 4.696 kare/sn |
| İşlemci | 64,5 sn | %46 | 95 °C | 12.133 kare/sn |

Yonga işi sekiz kat kısaltıyor ve bilgisayarı ısıtmıyor; çizim hızı düşse de ekranın gerektirdiğinin çok üstünde kalıyor. Yonga ana belleği paylaşır, Qwen için yaklaşık 3,7 GB. Enerji ölçülmedi, sayaç yönetici yetkisi istiyor.

## Ertelenenler ve nedenleri

| Öneri | Neden şimdi değil | Ne zaman yeniden bakılır |
|---|---|---|
| RTX'li bilgisayar | Oyun bilgisayarı, sürekli açık değil; mimari ona bağlanmaz, üzerine bir şey kurulmaz (karar, 01.01.2027). [Hazır betik](RTX_BILGISAYARI.md) duruyor | Kullanıcı isterse |
| Immich | Ayrı veritabanı, sunucu ve telefon uygulaması ister; resmin yazısını, garantisini ve ilişkisini belge altyapısı zaten çıkarıyor | Kişi yüzü tanıma gerekirse |
| Syncthing | İki cihaza da kurulum ister; kurulu KDE Connect ve rsync aynı işi tek yönde yapıyor | KDE Connect bağlantısı yetersiz kalırsa |
| Google Fotoğraflar API'si | Uygulamalar 2025'ten beri yalnız kendi yüklediklerini ya da kullanıcının tek tek seçtiklerini görebiliyor | Google erişimi açarsa |
| Docling, LangExtract, factur-x | Elektronik veri kurulu `pypdf` ile okunuyor; kalan belgelerde sorun metni okumak değil türü bilmek | Tablolu belgelerde tutar yanlış çıkarsa |
| Tür için benzer belgeye bakmak | 101 kesin belgede denendi: neredeyse kopyalar sayılmayınca 19 doğru, 24 yanlış | Örnek sayısı artarsa |
| Otomatik çalışma dökümü | Aynı kayıtlar ortak aramada ve „kaldığım yer“ bölümünde görünüyor | Kullanıcı saat dökümü isterse |
| Odoo proje zekâsı | Açık görevler zaten okunuyor; müşteri sistemine yeni erişim gerekir | Erişim kapsamı onaylanınca |
| Belge karşılaştırma | Sürümler saklanıyor, yan yana gösteren ekran yok | Kullanıcı isterse |
| Arama modelini değiştirmek (EmbeddingGemma 2) | 81 soruda MRR 0,859, bugünkü modelde 0,839; fark ölçüm hatasının içinde. Ekran yongasında dizinlemesi daha yavaş | Daha büyük bir ölçümde açık fark çıkarsa |
| Ayrı grafik veritabanı, GraphRAG, Graphiti | Canlıda birkaç yüz ilişki var; SQLite'ta dayanaklı ilişki ve geçmişe dönük soru yetiyor. İkisi de kayıt başına model çağırır | İlişkiler üzerinden çok adımlı bir soru cevapsız kalırsa |
| Dışarıdan iş akışı motoru (Temporal, DBOS) | Yarıda kalan işlem, onay ve tekrar koruması Sentient'in kendi görev günlüğüyle çözüldü | Birden çok bilgisayarda görev yürütülürse |
| Modelin yazdığı SQL | `count_up` altı hazır hesap yapar; serbest SQL süzgeci ve gizlilik sınırlarını atlatabilir | Hazır hesapların yetmediği gerçek sorular birikirse |
| „Diğer“ belgelere yerel modelle tür vermek | Türü kesin 20 belgede 15 doğru; „diğer“ için doğruluğu gösterecek etiket yok | Kullanıcı birkaç türü düzeltince |
| Android paylaş menüsü | Yukarıdaki HTTPS kararına bağlı | Karardan sonra |
| Veri şeffaflığı ekranı | Asistan hangi kaynağı gördüğünü söyleyebiliyor, günlük harcama kaydı var | Kullanıcı ayrı ekran isterse |
| Dinamik araç yükleme, token tahmini oranı | 15.000 sınırı gerçek sohbetlerde yetiyor | Sınıra takılan sohbet görülürse |

**Ayrı özellik olarak yapılmayacaklar:** ekonomik bağlam oluşturma, kişisel değişikliklerin takibi. İkisi de tarihli ve kaynaklı aynı kayıtlardan çıkıyor; ayrı sistem aynı bilgiyi iki yerde tutardı.

## Kaynak haritası

Bir kaynağın kendi sayfasında aranması yetmez. Ölçüt: sohbet bulup açabiliyor mu, görev okuyabiliyor mu, saatli kontrol görüyor mu, içinden iş çıkıyor mu, diğerlerine bağlanıyor mu (02.01.2027, koddan).

| Kaynak | Sohbet ve görev | Saatli kontrol | İş çıkarma | İlişki |
|---|---|---|---|---|
| Belge, fotoğraf, ekran görüntüsü | bulur ve açar | görmez | evet, yerelde | kişi, firma, ürün, proje, kopya |
| Mail | bulur ve açar | görmez | evet, yerelde | yalnız işin proje ve kişi alanı |
| Toplantı metni | bulur ve açar | görmez | evet, yerelde | yalnız proje |
| Telefon mesajı | bulur ve açar | görmez | evet, yerelde | yok |
| Joplin notu, Odoo görevi | bulur ve açar | izinli olanı görür | evet | yalnız proje |
| Günlük, git, kodlama oturumu | bulur ve açar | paylaşılan projeyi görür | evet | yalnız proje |
| Takvim | başlıkla bulur | başlık ve saat | hazırlık bildirimi | yok |
| Hafıza, eski sohbet | bulur | ilgili hafızayı görür | hafızadan evet | yok |

## Uygulama aşaması

01.01.2027'de uygulamaya geçildi. Yapılanlar: tek sohbet, dışarı çıkan metnin süzgeci, belge yönetimi (kimlik, sürüm, tür, tarih, ilişki, koleksiyon, kopya, geri alınabilir taşıma). Sıradaki: gerçek kullanımda doğrulama. 02.01.2027'de fotoğraflar belge altyapısına, belgeler ve fotoğraflar görevlerin sabit okuma araçlarına girdi.
