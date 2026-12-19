// Vercel Serverless Proxy: Streams latest signed SINBHA Windows/Android builds
// from your own website domain so users & apps never visit GitHub directly.
const REPO = 'kbtteja456-KBT/sinbha-releases';

module.exports = async function handler(req, res) {
  const urlPath = String(req.url || '').split('?')[0].toLowerCase();
  let platform = String(req.query?.platform || '').toLowerCase();
  if (!platform) {
    if (urlPath.includes('windows')) platform = 'windows';
    else if (urlPath.includes('android')) platform = 'android';
  }
  const fileKind = String(req.query?.file || (urlPath.endsWith('latest.yml') ? 'yml' : urlPath.endsWith('.blockmap') ? 'blockmap' : 'bin')).toLowerCase();
  if (!['windows', 'android'].includes(platform)) {
    return res.status(400).json({ error: 'Platform must be windows or android.' });
  }

  try {
    const listRes = await fetch(`https://api.github.com/repos/${REPO}/releases?per_page=100`, {
      headers: { 'User-Agent': 'sinbha-website-download-proxy' },
    });
    if (!listRes.ok) return res.status(502).json({ error: 'Release lookup failed.' });
    const releases = await listRes.json();
    const prefix = platform === 'windows' ? 'windows-v' : 'android-v';
    const latest = releases
      .filter((r) => !r.draft && r.tag_name.startsWith(prefix))
      .sort((a, b) => new Date(b.published_at) - new Date(a.published_at))[0];

    if (!latest) return res.status(404).json({ error: `No ${platform} release found.` });

    const assetName =
      platform === 'windows'
        ? fileKind === 'sha256'
          ? 'SINBHA-Setup.exe.sha256'
          : fileKind === 'yml'
            ? 'latest.yml'
            : fileKind === 'blockmap'
              ? 'SINBHA-Setup.exe.blockmap'
              : 'SINBHA-Setup.exe'
        : fileKind === 'sha256'
          ? 'SINBHA.apk.sha256'
          : 'SINBHA.apk';

    const asset = latest.assets?.find((a) => a.name === assetName);
    if (!asset) return res.status(404).json({ error: `Asset ${assetName} not found in ${latest.tag_name}.` });

    // Stream cleanly through your website URL for small manifests; redirect transparently for 108MB exe/apk
    if (fileKind === 'yml' || fileKind === 'sha256') {
      const upstream = await fetch(asset.browser_download_url, {
        headers: { 'User-Agent': 'sinbha-website-download-proxy' },
      });
      const text = await upstream.text();
      res.setHeader('Content-Type', 'text/plain; charset=utf-8');
      res.setHeader('Cache-Control', 's-maxage=60, stale-while-revalidate=300');
      return res.status(200).send(text);
    }

    res.setHeader('Cache-Control', 'no-cache');
    return res.redirect(302, asset.browser_download_url);
  } catch (err) {
    return res.status(500).json({ error: String(err.message || err) });
  }
}
