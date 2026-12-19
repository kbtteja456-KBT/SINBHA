// Vercel Serverless Function: Real-time release manifest for SINBHA website & apps
// Apps hit YOUR website (/api/latest) instead of calling GitHub directly.
const REPO = 'kbtteja456-KBT/sinbha-releases';

async function fetchRelease(tag) {
  const res = await fetch(`https://api.github.com/repos/${REPO}/releases/tags/${tag}`, {
    headers: { 'User-Agent': 'sinbha-website-proxy' },
  });
  if (!res.ok) return null;
  return res.json();
}

module.exports = async function handler(req, res) {
  try {
    const listRes = await fetch(`https://api.github.com/repos/${REPO}/releases?per_page=100`, {
      headers: { 'User-Agent': 'sinbha-website-proxy' },
    });
    if (!listRes.ok) {
      return res.status(502).json({ error: 'Unable to fetch release feed' });
    }
    const releases = await listRes.json();
    const sortDesc = (a, b) => new Date(b.published_at) - new Date(a.published_at);

    const winRel = releases.filter((r) => !r.draft && r.tag_name.startsWith('windows-v')).sort(sortDesc)[0];
    const andRel = releases.filter((r) => !r.draft && r.tag_name.startsWith('android-v')).sort(sortDesc)[0];

    const host = `https://${req.headers.host || 'sinbha.vercel.app'}`;
    const pickAsset = (rel, name) => rel?.assets?.find((a) => a.name === name) || null;

    const winExe = pickAsset(winRel, 'SINBHA-Setup.exe');
    const winSha = pickAsset(winRel, 'SINBHA-Setup.exe.sha256');
    const winYml = pickAsset(winRel, 'latest.yml');
    const andApk = pickAsset(andRel, 'SINBHA.apk');
    const andSha = pickAsset(andRel, 'SINBHA.apk.sha256');

    const getDigest = async (asset, shaAsset) => {
      const fromDigest = asset?.digest ? String(asset.digest).replace(/^sha256:/i, '') : '';
      if (fromDigest) return fromDigest;
      if (!shaAsset?.browser_download_url) return '';
      try {
        const sRes = await fetch(shaAsset.browser_download_url, { headers: { 'User-Agent': 'sinbha-website-proxy' } });
        if (sRes.ok) {
          const txt = (await sRes.text()).trim();
          return txt.split(/\s+/)[0] || '';
        }
      } catch (_) {}
      return '';
    };
    const [winSha256, andSha256] = await Promise.all([
      getDigest(winExe, winSha),
      getDigest(andApk, andSha),
    ]);

    res.setHeader('Cache-Control', 's-maxage=60, stale-while-revalidate=300');
    return res.status(200).json({
      updated_at: new Date().toISOString(),
      source: 'sinbha-website-proxy',
      windows: winRel
        ? {
            tag: winRel.tag_name,
            version: winRel.tag_name.replace(/^windows-v/, ''),
            published_at: winRel.published_at,
            size_bytes: winExe?.size || 0,
            download_url: `${host}/download/windows`,
            sha256: winSha256,
            checksum_url: winSha ? `${host}/download/windows?file=sha256` : null,
            latest_yml_url: winYml ? `${host}/download/windows?file=yml` : null,
            notes: winRel.body || '',
          }
        : null,
      android: andRel
        ? {
            tag: andRel.tag_name,
            version: andRel.tag_name.replace(/^android-v/, ''),
            published_at: andRel.published_at,
            size_bytes: andApk?.size || 0,
            download_url: `${host}/download/android`,
            sha256: andSha256,
            checksum_url: andSha ? `${host}/download/android?file=sha256` : null,
            notes: andRel.body || '',
          }
        : null,
      history: releases
        .filter((r) => !r.draft && (r.tag_name.startsWith('windows-v') || r.tag_name.startsWith('android-v')))
        .sort(sortDesc)
        .slice(0, 12)
        .map((r) => ({
          tag: r.tag_name,
          platform: r.tag_name.startsWith('windows-') ? 'windows' : 'android',
          version: r.tag_name.replace(/^(windows|android)-v/, ''),
          published_at: r.published_at,
          name: r.name,
          notes: r.body || '',
        })),
    });
  } catch (err) {
    return res.status(500).json({ error: String(err.message || err) });
  }
}
