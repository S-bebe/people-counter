# Android ilova (APK): «Odam hisoblagich»

Telefon odamlarni **o'zi sanaydi**. Noutbuk ham, internet ham kerak emas, hamma narsa telefonning ichida ishlaydi.

Ilova nima qiladi:
- **sanash:** kadrdagi odamlarni topadi (YOLO11n) va har birini kuzatib boradi (ByteTrack), shuning uchun bir odam ikki marta sanalmaydi. Chiziqdan kim kirgani va kim chiqqanini hisoblaydi;
- **faqat odamlar:** mashina, velosiped, soya va boshqa harakatlar sanalmaydi. Kuchsiz va qisqa iz qoldirganlar ham hisobga olinmaydi;
- **yosh va jins:** yuzga qarab taxminiy baholaydi (YuNet + InsightFace). Har bir odam uchun bir necha kadr bo'yicha o'rtacha olinadi;
- **statistika:** bugun, 7 kun va barcha vaqt bo'yicha jami odamlar, kirgan va chiqqanlar, erkak va ayollar, yosh guruhlari va soatlar kesimi;
- **CSV:** ma'lumotni Telegram yoki email orqali noutbukka yuborish mumkin;
- **GPS:** kamera turgan joy yoziladi;
- **«Ekran» tugmasi:** ekranni qoraytiradi, sanash esa davom etadi. Bu batareyani tejaydi.

Talablar: Android 8.0 yoki yangiroq.

## O'rnatish

1. Telefonda quyidagi sahifani oching: **https://github.com/S-bebe/people-counter/releases/tag/apk**
2. **PeopleCounter.apk** ni yuklab oling va oching.
3. Samsung so'rasa, *«Noma'lum ilovalarni o'rnatish»* ga ruxsat bering. Play Protect ogohlantirsa, **«Baribir o'rnatish»** ni bosing.

Ilovaning eski versiyasi (noutbukka ulanadigani) o'rnatilgan bo'lsa, avval uni o'chiring.

## Foydalanish

1. **«Sanashni boshlash»** ni bosing. Kamera, keyin joylashuv uchun ruxsat bering.
2. Telefonni odamlar o'tadigan joyga mahkamlang. Yuzlar ko'rinishi kerak, ko'z balandligidan sal yuqoriroq bo'lgani yaxshi.
3. **«Chiziq»** ni bosing va odamlar o'tadigan joyga ko'ndalang ikki nuqtaga teging. Chiziq keyingi safar ham eslab qolinadi.
4. Kirish va chiqish teskari sanalsa, **«⇅ Yo'nalish»** ni bosing.
5. Uzoq vaqt sanash uchun telefonni zaryadlovchi yoki power bankka ulang va **«Ekran»** ni bosing.

Ma'lumot har 2 soniyada telefonga yoziladi. Batareya tugasa ham, o'sha paytgacha sanalgani saqlanib qoladi.

## Xavfsizlik va maxfiylik

- **Kadrlar va yuzlar saqlanmaydi.** Video faqat xotirada qayta ishlanadi.
- **Bazada faqat raqamlar bor:** seans ichidagi vaqtinchalik raqam, vaqt, yo'nalish, taxminiy yosh va jins, kamera joyi.
- **Shaxs aniqlanmaydi:** yuz «izi» (embedding) hisoblanmaydi.
- **Ilovada internet ruxsati umuman yo'q**, ma'lumot telefondan chiqmaydi. Faqat siz «CSV ulashish» ni bossangiz, o'zingiz tanlagan joyga yuboriladi.
- **Yosh va jins faqat taxminiy baho.** Ularni muhim qarorlar uchun ishlatmang (masalan, voyaga yetganini tekshirish).

## Modellar va litsenziyalar

| Model | Vazifasi | Litsenziya |
|---|---|---|
| `yolo11n_416.onnx` | odamni topish | AGPL-3.0 (Ultralytics), kod ochiq bo'lishi kerak. Bu repozitoriy ochiq |
| `yunet_dynamic.onnx` | yuzni topish | MIT (OpenCV Zoo). Kirish o'lchami o'zgaruvchan qilingan, natijasi OpenCV bilan tekshirilgan |
| `genderage.onnx` | yosh va jins | InsightFace: **faqat notijorat foydalanish** |

## Tuzilishi

```
core/   — sof Kotlin: barcha hisob-kitoblar (telefonsiz ham sinaladi)
  Models.kt       — YOLO, YuNet, genderage (ONNX Runtime)
  ByteTracker.kt  — kuzatish (Kalman + ikki bosqichli moslash)
  LineCounter.kt  — chiziqni kesib o'tish
  Aggregator.kt   — yosh medianasi, jins ovozi, «haqiqiy odam» filtri
  Engine.kt       — bitta kadr uchun butun jarayon
  src/test/       — birlik testlari + Intel videolarida sinov (6/6 va 7/7)
app/    — Android: kamera (CameraX), ekranlar, SQLite
```

GitHub Actions har bir o'zgarishda `core` testlarini haqiqiy video kadrlarida ishga tushiradi, keyin APK'ni yig'adi (`.github/workflows/android.yml`).
