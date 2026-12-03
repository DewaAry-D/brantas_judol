-- ============================================================================
-- PRATINJAU AUDIT DATA LAMA (READ-ONLY SELECT SAJA)
-- Jalankan setelah migration_perbaikan.sql + scripts/backfill_root_domain.py.
-- Jika dijalankan sebelum backfill root_domain, ganti filter root_domain dengan
-- pencocokan pada normalized_url.
-- ============================================================================

-- 1. Ringkasan READY_TO_SUBMIT tanpa penilaian AI atau confidence < 0.85
--    (informasional untuk ditinjau bersama alur review AI eksternal)
SELECT
    status,
    ai_category,
    ai_confidence,
    left(ai_reason, 80) AS reason,
    COUNT(*) AS jumlah
FROM urls
WHERE status = 'READY_TO_SUBMIT'
  AND (
      ai_category IS NULL
      OR ai_confidence IS NULL
      OR ai_confidence < 0.85
  )
GROUP BY 1, 2, 3, 4
ORDER BY jumlah DESC;

-- 2. Jumlah READY_TO_SUBMIT pada 53 domain induk doorway kasino Rusia
SELECT COUNT(*) AS n_ready_doorway_rusia
FROM urls
WHERE status = 'READY_TO_SUBMIT'
  AND COALESCE(root_domain, split_part(normalized_url, '/', 1)) = ANY (ARRAY[
      '1222.buzz', '169.pics', '1890.website', '26casino.click', '3casino.cfd',
      '44d.buzz', '451.rest', '55x5.buzz', '5617.buzz', '667casino.buzz',
      '8047.buzz', '8casino.store', '98z.buzz', '9995.buzz', 'bj886.click',
      'bwr.casino', 'casino12u.buzz', 'casino23a.buzz', 'casino32.cfd',
      'casino34521.buzz', 'casino35.buzz', 'casino3d.store', 'casino5ru.team',
      'casino74.buzz', 'casino95207.buzz', 'casinogid.buzz', 'casinolol.lat',
      'casinonew.cfd', 'casinoof.store', 'casinoon.click', 'casinoox.store',
      'casinore.buzz', 'casinosll.buzz', 'casinosv.cfd', 'casinot22.buzz',
      'casinotop.cfd', 'casinotop.monster', 'casinotop.pics', 'casinotop.sbs',
      'casinoz.click', 'f01.click', 'fu9.team', 'h22.buzz', 'infofaq.click',
      'jcasino.team', 'kazi.buzz', 'ptcasino.click', 'rqcasino.online',
      'rtv.pics', 'sll.lol', 'slotos.team', 'topcasino.mom', 'tops5.buzz'
  ]);

-- 3. Jumlah READY_TO_SUBMIT pada domain review/afiliasi, toko APK, platform & Roulette77
SELECT
    COALESCE(root_domain, split_part(normalized_url, '/', 1)) AS domain_induk,
    COUNT(*) AS jumlah
FROM urls
WHERE status = 'READY_TO_SUBMIT'
  AND (
      COALESCE(root_domain, split_part(normalized_url, '/', 1)) = ANY (ARRAY[
          'lcb.org', 'lcb.it', 'lcbonus.fr', 'askgamblers.com',
          'wizardofodds.com', 'worldcasinodirectory.com',
          'casinobonusstreak.com', 'realmoneyaction.com',
          'casino-online.com', 'casino-on-line.com', 'gpwa.org',
          'casino.guru', 'casino.org', 'apkpure.com', 'apkpure.net',
          't.me', 'telegram.me', 'twitch.tv', 'kick.com',
          'lc.chat', 'zendesk.com', 'blogger.com', 'bit.ly', 'cutt.ly'
      ])
      OR normalized_url ~* '(^|[.])roulette77'
  )
GROUP BY 1
ORDER BY jumlah DESC;

-- 4. Breakdown seluruh stok READY_TO_SUBMIT per ai_category
SELECT
    COALESCE(ai_category, '(NULL)') AS ai_category,
    COUNT(*) AS jumlah
FROM urls
WHERE status = 'READY_TO_SUBMIT'
GROUP BY 1
ORDER BY jumlah DESC;
