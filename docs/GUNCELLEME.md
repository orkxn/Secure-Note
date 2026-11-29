# Güncelleme rehberi

Canlı kurulumu güncellemek için kullanılan kontrol listesi. Sunucuda çalışan bir kurulum için
her güncellemede bu sırayla ilerle.

## Her güncellemeden önce

- [ ] Kullanıcılara kısa bir duyuru yap; trafiğin az olduğu bir saat seç (birkaç dakika kesinti olur).
- [ ] Değişiklik notunu oku: `git log --oneline <eski-commit>..origin/main`
- [ ] Yeni bir `.env` anahtarı gerekiyor mu? Bu sürümde gerekenleri aşağıdaki "Sürüm notları" bölümünde ara.
- [ ] Sunucuda yerel değişiklik yok mu: `git status` boş olmalı.

## Güncelleme

Tek komutla (yedek, güncelleme, yeniden başlatma ve kontrol birlikte yapılır):

```bash
cd /srv/magdurlar/secure-note
./scripts/update.sh
```

Betik sırayla şunları yapar ve bir adımda hata olursa durur:

1. `.env` ve kod kontrolü (yerel değişiklik varsa durur)
2. Veri volume'unun tam yedeği (`~/backups/storage-<tarih>.tar.gz`) ve `.env` yedeği
3. `git pull --ff-only`
4. `docker compose up --build -d` (migration'lar otomatik çalışır)
5. Sağlık kontrolü (`/healthz`, en fazla 2 dakika)

Betik **veriyi silmez**: `docker compose down -v` ve volume silme komutları kullanılmaz.

## Güncellemeden sonra

- [ ] Giriş yap, bir notu indir, admin sayfalarını (kullanıcılar, doküman yönetimi, indirme kayıtları) aç.
- [ ] Yeni bir özellik eklendiyse onu bir kez dene.
- [ ] İndirme kaydında IP'nin göründüğünü kontrol et (Cloudflare ayarı bozulmadı mı).
- [ ] Logda hata yok: `docker compose logs --tail 50 web`
- [ ] Eski yedekleri temizle: 60 günden eski yedekleri sil (`~/backups`), güncel yedeği sunucu dışına taşı.

## Geri dönüş

Güncelleme kötü giderse (betik kendisi geri almaz):

```bash
git checkout <eski-commit>          # betiğin çıktısında yazar
docker compose up --build -d
```

Veri bozulduysa yedekten geri yükle (README'deki "Geri yükleme" bölümü). Yeni sürümde eklenen
veritabanı sütunları eski sürüm tarafından görmezden gelinir; çoğu güncellemede geri dönüş için veri
geri yüklemesi gerekmez.

## Sürüm notları

Her güncellemede bu tabloya bir satır ekle.

| Sürüm (commit) | Değişiklik | Sunucuda yapılacak ek iş |
|---|---|---|
| `a9352d7` | Öğrenci not yükleme, "Notlarım", yeni arayüz, `show_uploader` sütunu | Yok. Migration otomatik. KVKK metnine yüklenen notlar bölümü eklendi; kullanıcılara duyur. |
| `c2a065a` ve öncesi | Saklama süresi, Cloudflare IP başlığı, favicon, kurulum belgeleri | Sunucu `.env`'inde `CLIENT_IP_HEADER=CF-Connecting-IP` ve `FORWARDED_ALLOW_IPS=*` olmalı. |

## Yıllık ve sık kontroller

- [ ] `.env` yedeğinin güncel olduğunu kontrol et (`SECRET_KEY` değişmemeli; değişirse herkes çıkış yapar).
- [ ] Docker imajlarını ve sunucu güvenlik güncellemelerini kontrol et (`apt update && apt upgrade`).
- [ ] Yedekten geri yükleme testini yılda en az bir kez yerelde yap.
- [ ] Cloudflare panelinde SSL/TLS **Full**, **Always Use HTTPS** açık; **Remove visitor IP headers** kapalı.
- [ ] KVKK metni ve saklama süresi hâlâ geçerli mi (hukuki görüş gerekirse uzmana danış).
