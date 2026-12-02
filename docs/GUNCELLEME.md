# Güncelleme rehberi

Canlı kurulumu güncellemek için kullanılan kontrol listesi. Sunucuda çalışan bir kurulum için
her güncellemede bu sırayla ilerle.

## Her güncellemeden önce

- [ ] Kullanıcılara kısa bir duyuru yap; trafiğin az olduğu bir saat seç (yeniden başlatma sırasında kısa bir kesinti olur).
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
2. `scripts/backup.sh` ile yedek (site çalışmaya devam eder; `BACKUP_AGE_RECIPIENT` varsa şifreli)
3. `git pull --ff-only`
4. `docker compose build` (eski sürüm çalışmaya devam eder; derleme hata verirse kod geri alınır)
5. `docker compose up -d` (migration'lar otomatik çalışır)
6. Sağlık kontrolü (`/healthz` artık veritabanını ve depolamayı da yoklar, en fazla 2 dakika)

Betik **veriyi silmez**: `docker compose down -v` ve volume silme komutları kullanılmaz.

## Güncellemeden sonra

- [ ] Giriş yap, bir notu indir, admin sayfalarını (kullanıcılar, doküman yönetimi, indirme kayıtları) aç.
- [ ] Yeni bir özellik eklendiyse onu bir kez dene.
- [ ] İndirme kaydında IP'nin göründüğünü kontrol et (Cloudflare ayarı bozulmadı mı).
- [ ] Logda hata yok: `docker compose logs --tail 50 web`
- [ ] Güncel yedeği sunucu dışına taşı. `~/backups` içindeki eski yedekleri `scripts/backup.sh` kendisi siler.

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
| (sonraki sürüm) | Giriş sayfasında "Şifremi unuttum" (e-postayla 1 saat geçerli bağlantı); kayıtta e-posta doğrulaması (doğrulanmadan onay yok, 7 günde doğrulanmayan başvuru silinir); günlük e-posta sınırı (`MAIL_DAILY_LIMIT`) | 1) Migration yok. Relay'in günlük sınırına göre `.env`'e `MAIL_DAILY_LIMIT` yaz (varsayılan 250; Brevo ücretsiz planı 300). 2) Güncellemeden önce onay bekleyen başvurular doğrulanmamış görünür: yönetici onaylayamaz; kullanıcı giriş yapmayı denediğinde bağlantı gider. Bu başvurular 7 gün içinde doğrulanmazsa silinir; önemli olanları güncellemeden önce onayla. 3) Mevcut aktif hesaplar etkilenmez. 4) KVKK metni güncellendi; kullanıcılara duyur. |
| 8a5a8aa | Ders takibi ve e-posta bildirimi (`/account/courses`), e-posta adresi doğrulama, tek tıkla abonelikten çıkma, `send-test-mail` komutu | 1) Migration yeni tablolar ekler, mevcut veriye dokunmaz. 2) E-posta ayarları girilene kadar bildirim gönderilmez; kullanıcılar dersleri yine seçebilir. 3) E-postayı açmak için README "E-posta bildirimleri": relay hesabı, Cloudflare DNS kayıtları (DKIM/DMARC), `.env`'e `PUBLIC_BASE_URL` ve `SMTP_*`/`MAIL_FROM`, sonra `docker compose up -d` ve `python -m app.cli send-test-mail --to <adres>`. 4) `PUBLIC_BASE_URL` sabit olmalı (Quick Tunnel adresi olmaz). 5) KVKK metnine bildirimler ve gönderim hizmeti eklendi; kullanıcılara duyur. |
| (bu sürüm) | Ders kodu birleştirme (`CENG383` = `CENG 383`), arama/sayfalama, not düzenleme ve geri çekme, parola sıfırlama bağlantısı, iki adımlı doğrulama (yöneticiye zorunlu), hesap kapatma, denetim kaydı, OCR'lı soruşturma, sayfa başına filigran, PDF işçi süreçleri, ayrı ve ağsız `converter` konteyneri, salt okunur konteynerler, WAL, `scripts/backup.sh` | 1) Bu sürümün `update.sh`'ı henüz sunucuda değil: bu güncellemeyi eski betikle yap (`./scripts/update.sh`), sonra `docker compose ps` ile `web` ve `converter` konteynerlerinin "healthy" olduğunu kontrol et. 2) Migration mevcut ders adlarını tek yazıma çevirir. 3) Yöneticiler ilk girişte 2FA kurmalı (telefonda bir kimlik doğrulama uygulaması gerekir). 4) `age-keygen` ile anahtar üret, açık anahtarı `.env`'e `BACKUP_AGE_RECIPIENT` olarak yaz, `scripts/backup.sh`'ı cron'a ekle (README, Yedekleme). 5) KVKK metni güncellendi (hesap kapatma, güvenlik kayıtları, OCR); kullanıcılara duyur. |
| `a9352d7` | Öğrenci not yükleme, "Notlarım", yeni arayüz, `show_uploader` sütunu | Yok. Migration otomatik. KVKK metnine yüklenen notlar bölümü eklendi; kullanıcılara duyur. |
| `c2a065a` ve öncesi | Saklama süresi, Cloudflare IP başlığı, favicon, kurulum belgeleri | Sunucu `.env`'inde `CLIENT_IP_HEADER=CF-Connecting-IP` ve `FORWARDED_ALLOW_IPS=*` olmalı. |

## Yıllık ve sık kontroller

- [ ] `.env` yedeğinin güncel olduğunu kontrol et (`SECRET_KEY` değişmemeli; değişirse herkes çıkış yapar).
- [ ] Docker imajlarını ve sunucu güvenlik güncellemelerini kontrol et (`apt update && apt upgrade`).
- [ ] Yedekten geri yükleme testini yılda en az bir kez yerelde yap.
- [ ] Cloudflare panelinde SSL/TLS **Full**, **Always Use HTTPS** açık; **Remove visitor IP headers** kapalı.
- [ ] KVKK metni ve saklama süresi hâlâ geçerli mi (hukuki görüş gerekirse uzmana danış).
