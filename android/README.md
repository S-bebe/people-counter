# Android ilova (APK): «Odam hisoblagich»

Telefon uchun alohida ilova. Ilova kamera va ekran vazifasini bajaradi. Odamlarni aniqlash, kuzatish, yosh baholash va saqlash noutbukda ishlaydi.

Ilova nima qiladi:
- **ulanish:** noutbukdagi QR-kodni bir marta skanerlaysiz, keyin u o'zi ulanadi. Sertifikatni qo'lda o'rnatish shart emas;
- **kamera:** orqa kamera tasvirini noutbukka yuboradi va ekranda ramkalarni, yoshni hamda hisoblagichlarni ko'rsatadi;
- **chiziq:** «Chiziq» tugmasi bilan hisoblash chizig'ini ekranga ikki marta teginib belgilaysiz;
- **GPS:** kameraning joylashuvini avtomatik yuboradi;
- **sayt:** noutbukdagi saytning o'zi ilova ichida ochiladi: statistika, grafiklar, xarita, voqealar va veb-kamera. Brauzer kerak emas va sertifikat haqida ogohlantirish chiqmaydi;
- **ekran:** ilova ochiq turganda ekran o'chmaydi.

Talablar: Android 8.0 yoki yangiroq (Samsung qurilmalari bilan mos), noutbuk bilan bitta Wi-Fi tarmog'i.

## Tayyor APK'ni yuklab olish (GitHub)

APK bulutda, GitHub Actions'da avtomatik yig'iladi (`.github/workflows/android.yml`). `android/` papkasidagi har bir o'zgarishdan keyin yangi fayl chiqadi.

1. Telefonda repozitoriy sahifasini oching → **Releases** → **«Android ilova (APK)»**.
2. **PeopleCounter.apk** ni bosib yuklab oling.

Yangi versiya o'rnatilmasa («ilova o'rnatilmadi» xabari), eski ilovani o'chirib, keyin qayta o'rnating.

## APK'ni o'zingiz yig'ish (Android Studio)

1. [Android Studio](https://developer.android.com/studio)ni o'rnating. Unga JDK va Android SDK ham kiradi.
2. **File → Open** orqali shu papkani oching: `C:\Users\user\people-counter\android`.
3. Birinchi ochilishda Gradle kerakli kutubxonalarni yuklab oladi. Buning uchun internet kerak va bir necha daqiqa vaqt ketadi.
   - «Gradle wrapper» haqida so'rasa, **OK / Use Gradle wrapper** ni tanlang.
4. **Build → Build App Bundle(s) / APK(s) → Build APK(s)** ni bosing.
5. Tayyor fayl shu yerda bo'ladi: `android\app\build\outputs\apk\debug\app-debug.apk`.

## Telefonga o'rnatish

**USB orqali (eng oson):**
1. Telefonda dasturchi rejimini yoqing: *Sozlamalar → Telefon haqida → Dasturiy ta'minot ma'lumotlari → «Yig'ish raqami»* ni 7 marta bosing.
2. *Dasturchi sozlamalari → USB orqali tuzatish* ni yoqing.
3. Telefonni USB bilan ulang va Android Studio'da ▶ **Run** ni bosing.

**APK fayl orqali:**
1. `app-debug.apk` faylini telefonga o'tkazing (Telegram, USB yoki Google Drive orqali) va oching.
2. Samsung so'rasa, *«Noma'lum ilovalarni o'rnatish»* ga ruxsat bering.

## Foydalanish

1. Noutbukda dasturni ishga tushiring: `start.bat`. Brauzerda QR-kodli sahifa ochiladi.
2. Ilovani oching → **«QR-kodni skanerlash»** → noutbukdagi **1-QR-kod**ni skanerlang.
3. Kamera, keyin joylashuv uchun ruxsat bering.
4. Telefonni odamlar o'tadigan joyga mahkamlang. **«Chiziq»** ni bosib, oqimga ko'ndalang ikki nuqtaga teging.

Holat qatoridagi xabarlar:

| Xabar | Nima qilish kerak |
|---|---|
| «Noutbuk bilan aloqa yo'q…» | noutbukda dastur ishlayaptimi, ikkalasi bitta Wi-Fi'dami, tekshiring. Ilova o'zi qayta ulanadi |
| «Noutbukda boshqa manba tanlangan» | noutbukda `start-webcam.bat` emas, `start.bat` ni ishga tushiring |
| «Ruxsat yo'q» | noutbukda `--rotate-token` ishlatilgan; QR-kodni qayta skanerlang |
| «Sertifikat … mos kelmadi» | boshqa qurilma o'zini noutbuk qilib ko'rsatmoqda yoki noutbukdagi `data\certs` o'chirilgan. Noutbukdagi yangi QR-kodni skanerlang |

Noutbukning IP manzili o'zgarsa (boshqa Wi-Fi), **«Boshqa noutbukka ulanish»** → QR-kodni qayta skanerlang.

## Xavfsizlik

- Ilova faqat noutbukdagi dastur yaratgan sertifikatga ishonadi. Ilova sertifikatni yuklab olgach, uni QR-koddagi SHA-256 «barmoq izi» bilan solishtiradi.
- Kadrlar telefonda ham, noutbukda ham diskka saqlanmaydi. Ma'lumotlar bazasiga faqat raqamlar yoziladi.
- Token va sertifikat ilovaning shaxsiy xotirasida saqlanadi.

## Tuzilishi

```
app/src/main/java/uz/peoplecounter/app/
  MainActivity.kt    — ulanish ekrani, QR skanerlash
  CameraActivity.kt  — CameraX → JPEG → WSS, natijalarni ko'rsatish, GPS, chiziq
  OverlayView.kt     — ramkalar, yosh, chiziq
  WebActivity.kt     — butun sayt WebView ichida; sertifikat faqat QR-koddagi CA bilan imzolangan bo'lsa qabul qilinadi
  Net.kt             — sertifikatni tekshirish va pinning, HTTPS/WSS (OkHttp)
  ServerConfig.kt    — QR-kodni tahlil qilish, sozlamalarni saqlash
```

Protokol veb-versiya bilan bir xil: `wss://<ip>:8443/ws/camera?t=<token>`. JPEG kadrlar yuboriladi, javobga `ack` va `result` JSON keladi, GPS va chiziq esa JSON xabarlar sifatida jo'natiladi.
