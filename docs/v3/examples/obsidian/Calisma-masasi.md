# Çalışma masası

Hedefin ve projenin bağlantısını buraya ekle. İşleri tablodan aç,
değişikliği V3 üzerinden yap. Son görünüm tanınmayan durumları da içerir.

> Yalnız yerel kullanım için. Bu listeler özel ve eski notları da gösterebilir.
> Paylaşmadan önce içeriği kontrol et. V3 erişim kuralları burada uygulanmaz.

## İşler

```base
filters:
  and:
    - 'file.ext == "md"'
    - 'file.inFolder("tasks")'
    - 'note.kind == "task"'
formulas:
  kayit: 'file.asLink(file.path)'
  is: 'note.title'
  durum: 'note.status'
  tarih: 'note.due_at'
properties:
  formula.kayit:
    displayName: Kaynak
  formula.is:
    displayName: İş
  formula.durum:
    displayName: Durum
  formula.tarih:
    displayName: Tarih
views:
  - type: table
    name: Sırada
    filters:
      or:
        - 'note.status == "active"'
        - 'note.status == "inbox"'
    order:
      - formula.kayit
      - formula.is
      - formula.tarih
      - formula.durum
  - type: table
    name: Bekleyen
    filters:
      or:
        - 'note.status == "waiting"'
        - 'note.status == "blocked"'
    order:
      - formula.kayit
      - formula.is
      - formula.tarih
      - formula.durum
  - type: table
    name: Geçmiş
    filters:
      or:
        - 'note.status == "done"'
        - 'note.status == "cancelled"'
    order:
      - formula.kayit
      - formula.is
      - formula.tarih
      - formula.durum
  - type: table
    name: Tümü
    order:
      - formula.kayit
      - formula.is
      - formula.tarih
      - formula.durum
```

## Bilgi

```base
filters:
  and:
    - 'file.ext == "md"'
    - or:
        - 'file.inFolder("knowledge/concepts")'
        - 'file.inFolder("knowledge/connections")'
formulas:
  kaynak: 'file.asLink(file.path)'
  klasor: 'file.folder'
properties:
  formula.kaynak:
    displayName: Notu aç
  formula.klasor:
    displayName: Klasör
  file.mtime:
    displayName: Son değişiklik
views:
  - type: table
    name: Kavramlar ve bağlantılar
    order:
      - formula.kaynak
      - formula.klasor
      - file.mtime
```
