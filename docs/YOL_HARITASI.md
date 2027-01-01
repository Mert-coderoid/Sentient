# Yol haritası

Durum: 01.01.2027. Yapılanların ayrıntısı ve doğrulama basamakları [KISISEL_ASISTAN.md](KISISEL_ASISTAN.md) içindedir. Burada süren, bekleyen ve ertelenen işler gerekçesiyle durur.

İlk geliştirme aşaması 01.01.2027'de kapandı. Aşağıda açık kalanlar üç ayrı türdür: kullanıcının yapacağı adımlar, kendi zamanında görülecek işler ve gerçek kullanımda henüz doğrulanmamış özellikler. Hiçbiri sonraki aşamanın şartı değildir.

## Kullanıcının yapacağı adımlar

1. Telefonda KDE Connect'e bildirim erişimi vermek. Verilmeden WhatsApp, SMS ve cevapsız arama okunamaz.
2. Telefon yedeğini açmak: `telefona-yedek --parola`, parolayı bilgisayar dışında da saklamak, sonra `systemctl --user enable --now telefona-yedek.timer`.
3. HTTPS kararı (aşağıda).
4. İsterse ChatGPT ve Claude.ai dışa aktarımlarını indirmek. Arama yerelde kalır; sohbete açılması ayrı izindir.
5. Gmail hesabının bağlanıp bağlanmayacağı.
6. Bilgisayarı uygun bir zamanda yeniden başlatmak; oturum açılmadan başlamayı ancak bu doğrular.
7. Gerçek telefonda bir kez belge istemek, görev açmak ve komut onaylamak.
8. Gelen bildirimleri puanlamak. Puan yokken fayda ölçülemez, başarı sayılmaz.
9. Anthropic API anahtarını yenilemek.

## Bir izin ya da karar bekleyenler

| İş | Hazır olan | Eksik olan |
|---|---|---|
| Ekran yongasının yerel modele açılması | Ayar hazır; olmazsa işlemciyle sürer | Kullanıcının bilgisayar parolası |
| RTX'li bilgisayar | [Kurulum ve deneme betiği](RTX_BILGISAYARI.md) | Cihazın ağa eklenmesi; gerçek veri ayrı onay |
| Fotoğraf arşivi (Immich) | Envanter çıkarıldı, yalnız sayı, boyut ve tarih | Kullanıcının kararı |
| Dosya taşıma ve adlandırma | Önizleme, geri alma | Her liste için ayrı onay |
| Yedeğin ikinci yeri | `telefona-yedek`: şifreli kopya, geri okuma ve deneme geri yüklemesi; zamanlayıcı hazır ve kapalı | Parola ve açılması (2. adım) |
| Gmail | İkinci posta hesabı kodu, uydurma iki hesapla denendi | Hesabın bağlanması |
| ChatGPT ve Claude.ai geçmişi | Dışa aktarılan dosyada yerel arama, uydurma arşivlerle denendi | Dosyaların kendisi; sohbete açılması ayrı izin |
| WhatsApp, SMS, cevapsız arama | Okuma, süzme ve iş çıkarma; gruplar kapalı | Telefonda KDE Connect'in bildirim izni |
| Gizli bağlantı (HTTPS) | Bağlantısız açılan sayfa (servis işçisi) yazıldı, bu bilgisayarda denendi; telefonda ancak HTTPS ile çalışır | Tailscale'de sertifikanın açılması |

## Süren işler

- **Profil öğrenme:** onaylı çağrıların kalanı 01–03.01.2027'de saat 12.30'da.
- **Haftalık profil:** canlıdaki ilk çalışması 06.01.2027 akşamı.
- **Gece bakımı:** canlıda hatasız bitti; gerçek bir birleştirme henüz görülmedi.
- **Oturum açılmadan başlama:** kasasız ve ekransız ortamda denendi, gerçek yeniden başlatma yapılmadı.
- **Yerel modelin birikimi:** 01.01.2027'de 173 toplantı, 159 sohbet ve 10 hafıza kaydı sırada. Ek çalışmayla 1–2 gün, onsuz 5–8 gün (hesap).
- **Görev takibi:** plan, onay ve sonuç bildirimi testte; gerçek bir görev henüz görülmedi.
- **Windows envanteri:** bağlantı yok. Telefonun ve bu bilgisayarın fotoğraf ve video sayımı 01.01.2027'de yapıldı.
- **Belgelerin okunması:** canlıda açık. Bilgisayar kullanılırken her turda az sayıda dosya okunur, boşta hızlanır.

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

## Ertelenenler ve nedenleri

| Öneri | Neden şimdi değil | Ne zaman yeniden bakılır |
|---|---|---|
| Otomatik çalışma dökümü | Aynı kayıtlar ortak aramada ve „kaldığım yer“ bölümünde görünüyor | Kullanıcı saat dökümü isterse |
| Odoo proje zekâsı | Açık görevler zaten okunuyor; müşteri sistemine yeni erişim gerekir | Erişim kapsamı onaylanınca |
| Belge karşılaştırma | Sürümler saklanıyor, yan yana gösteren ekran yok | Kullanıcı isterse |
| Arama modelini değiştirmek (EmbeddingGemma 2) | 81 soruda MRR 0,859, bugünkü modelde 0,839; fark ölçüm hatasının içinde. Ekran yongasında dizinlemesi daha yavaş | Daha büyük bir ölçümde açık fark çıkarsa |
| Android paylaş menüsü | Yukarıdaki HTTPS kararına bağlı | Karardan sonra |
| Anlamla görsel arama | Ek model ve işlemci yükü; önce görüntüdeki metin yeterli mi görülmeli | Görüntü klasörleri okununca |
| Veri şeffaflığı ekranı | Asistan hangi kaynağı gördüğünü söyleyebiliyor, günlük harcama kaydı var | Kullanıcı ayrı ekran isterse |
| Dinamik araç yükleme, token tahmini oranı | 15.000 sınırı gerçek sohbetlerde yetiyor | Sınıra takılan sohbet görülürse |

**Ayrı özellik olarak yapılmayacaklar:** ekonomik bağlam oluşturma, kişisel değişikliklerin takibi. İkisi de tarihli ve kaynaklı aynı kayıtlardan çıkıyor; ayrı sistem aynı bilgiyi iki yerde tutardı.

## Mahmut aşaması

01.01.2027'de uygulamaya geçildi. Yapılanlar: tek sohbet, dışarı çıkan metnin süzgeci, belge yönetimi (kimlik, sürüm, tür, tarih, ilişki, koleksiyon, kopya, geri alınabilir taşıma). Sıradakiler: fotoğraf kararı, RTX'li bilgisayar, gerçek kullanımda doğrulama.
