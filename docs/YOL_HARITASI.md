# Yol haritası

Durum: 01.01.2027. Yapılanların ayrıntısı ve doğrulama basamakları [KISISEL_ASISTAN.md](KISISEL_ASISTAN.md) içindedir. Burada süren, bekleyen ve ertelenen işler gerekçesiyle durur.

## Bir izin ya da karar bekleyenler

| İş | Hazır olan | Eksik olan |
|---|---|---|
| Birleştirilmiş sürüme geçiş | Ayrı dalda birleştirildi, bütün testler yeşil. Canlı verinin kopyasında geçiş, geri yükleme ve eski sürüme dönüş denendi | Canlıya alma onayı |
| Yedeğin ikinci yeri | Her gün aynı diske yedek | Hangi cihaz ve parolanın nerede duracağı |
| Kişisel klasörlerin dizinlenmesi | Klasör dizini ve görüntü okuma kurulu | Hangi klasörlerin okunacağı |
| Yerel modelin günlük sınırı | Ölçüm ve öneri aşağıda | Yeni sınırın onayı |
| Gmail | İkinci posta hesabı kodu, uydurma iki hesapla denendi | Hesabın bağlanması |
| ChatGPT geçmişi | Dışa aktarılan dosyada arama | Dosyanın kendisi; sohbete açılması ayrı izin |
| WhatsApp, SMS, cevapsız arama | Okuma, süzme ve iş çıkarma; gruplar kapalı | Telefonda KDE Connect'in bildirim izni |
| Gizli bağlantı (HTTPS) | Aşağıdaki karşılaştırma | Tailscale'de sertifikanın açılması |

## Süren işler

- **Profil öğrenme:** onaylı çağrıların kalanı 01–03.01.2027'de saat 12.30'da.
- **Haftalık profil:** canlıdaki ilk çalışması 06.01.2027 akşamı.
- **Gece bakımı:** canlıda hatasız bitti; gerçek bir birleştirme henüz görülmedi.
- **Oturum açılmadan başlama:** kasasız ve ekransız ortamda denendi, gerçek yeniden başlatma yapılmadı.
- **Görev takibi:** plan, onay ve sonuç bildirimi testte; gerçek bir görev henüz görülmedi.
- **Telefon ve Windows envanteri:** bağlantı ya da dışa aktarım olmadığı için başlamadı; bu bilgisayardaki arşivin envanteri duruyor.

## Yerel modelin günlük sınırı

Ölçülen: bir soru ortalama 33–35 saniye. 60 soru günde yaklaşık 31 dakikadır. Model çalışırken kullanıcının tek çekirdekli işi yaklaşık 1,6 kat uzuyor; düşük öncelik ve daha az iş parçacığı bunu düzeltmedi.

| Yol | Artısı | Eksisi |
|---|---|---|
| Sabit sayı (bugünkü) | Basit, öngörülebilir | Kısa ve uzun soruyu aynı sayar, bilgisayar boşken de durur |
| İşlemci süresi bütçesi | Yükü doğru ölçer | Kullanıcı çalışırken yine yavaşlatır |
| Yalnız boşta | Kullanıcıyı hiç yavaşlatmaz | Bilgisayar hiç boş kalmazsa acil iş de bekler |
| Yüke göre değişen | Boşluğu iyi kullanır | Yük düşükken bile kullanıcı yavaşlar, davranışı zor açıklanır |

Öneri: 60 soru her zaman için kalır. Bilgisayar 10 dakika kullanılmazsa günde en çok 120 dakika ek çalışma olur ve kullanıcı dönünce yeni soru başlamaz. 181 parçalık birikim bugünkü hızla yaklaşık 36 gün, öneriyle bir iki gece sürer (hesap, henüz denenmedi). Boşta olma bilgisini masaüstü veriyor (`ext_idle_notifier_v1`); yalnız „boşta“ ve „geri geldi“ bilgisi gelir, tuşlar görülmez. İşaret bu bilgisayarda denendi, „geri geldi“ kısmı henüz görülmedi. Sınır onaysız değişmez.

## Telefondan gönderme: HTTPS ve ntfy

- **Yapılan:** mesajın kimliği telefonda oluşur, motor aynı mesajı bir kez çalıştırır, açık sayfa bağlantı gelene kadar mesajı saklar. Geç ulaşan mesaj yeniden onay ister.
- **Eksik:** sayfa kapalıyken ve bilgisayara ulaşılamıyorken yeniden açılamaz. Bunu çözen servis işçisi [yalnız güvenli bağlantıda](https://developer.mozilla.org/en-US/docs/Web/API/Service_Worker_API) çalışır. Mikrofon da aynı şeyi ister.
- **HTTPS (önerilen):** Tailscale sertifikası yeni uygulama ya da sunucu istemez, ağ dışına kapı açmaz. Bedeli: [bilgisayarın ve ağın adı herkese açık bir sertifika listesinde görünür](https://tailscale.com/kb/1153/enabling-https). Ad kişisel bilgi içeriyorsa önce değiştirilmelidir.
- **ntfy ile paylaşma:** Android'in paylaş menüsü [destekleniyor](https://docs.ntfy.sh/subscribe/phone/). ntfy sunucusu da aynı bilgisayarda olduğu için bilgisayar kapalıyken bir şey kazandırmaz; gelen mesajın komut sayılması ayrıca bir yetki kapısı ister. Bu yüzden ikinci sırada.
- **Ayrı mobil uygulama:** gerekçesi yok; yukarıdaki ikisi yetiyor.

## Ertelenenler ve nedenleri

| Öneri | Neden şimdi değil | Ne zaman yeniden bakılır |
|---|---|---|
| Otomatik çalışma dökümü | Aynı kayıtlar ortak aramada ve „kaldığım yer“ bölümünde görünüyor | Kullanıcı saat dökümü isterse |
| Odoo proje zekâsı | Açık görevler zaten okunuyor; müşteri sistemine yeni erişim gerekir | Erişim kapsamı onaylanınca |
| Belge karşılaştırma | İki sürümü olan belge bugünkü klasörlerde az | Kişisel klasörler dizinlenince |
| Süresi dolan belgeler | Okunan klasörlerin 2.436 parçasında tarihi belli yalnız 6 süre var, gelecekte olan 1. Kişisel belgeler bu klasörlerde değil | Kişisel klasörler dizinlenince |
| Android paylaş menüsü | Yukarıdaki HTTPS kararına bağlı | Karardan sonra |
| Anlamla görsel arama | Ek model ve işlemci yükü; önce görüntüdeki metin yeterli mi görülmeli | Görüntü klasörleri okununca |
| Veri şeffaflığı ekranı | Asistan hangi kaynağı gördüğünü söyleyebiliyor, günlük harcama kaydı var | Kullanıcı ayrı ekran isterse |
| Dinamik araç yükleme, token tahmini oranı | 15.000 sınırı gerçek sohbetlerde yetiyor | Sınıra takılan sohbet görülürse |
| Aylık geri yükleme provası | Prova betikle yapılıyor; kendiliğinden çalışması yeni sürekli iş olur | İkinci yedek yeri kurulunca |

**Ayrı özellik olarak yapılmayacaklar:** ürün ve belge ilişkileri, ekonomik bağlam oluşturma, kişisel değişikliklerin takibi. Üçü de tarihli ve kaynaklı aynı kayıtlardan çıkıyor; ayrı sistem aynı bilgiyi iki yerde tutardı.
