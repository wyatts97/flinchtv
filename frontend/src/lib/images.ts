// The widths the backend keeps a preview in (PREVIEW_WIDTHS in api_channels.py).
const PREVIEW_WIDTHS = [320, 640, 1280]

/**
 * `src`, `srcSet` and `sizes` for a channel's live preview, so a tile fetches
 * and decodes a picture about its own size rather than the full 1280 pixels.
 * `sizes` says how wide the tile is, in CSS terms.
 */
export function previewImage(url: string, sizes: string) {
  const join = url.includes('?') ? '&' : '?'
  return {
    // Before `src`, or Safari starts on that one first.
    sizes,
    srcSet: PREVIEW_WIDTHS.map((width) => `${url}${join}w=${width} ${width}w`).join(', '),
    src: url,
  }
}

/** A Twitch VOD thumbnail, asked for at the size of a table row. */
export function vodThumbnail(url: string): string {
  return url.replace(/-\d+x\d+(?=\.\w+$)/, '-320x180')
}
