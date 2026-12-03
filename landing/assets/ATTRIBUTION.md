# Asset attribution

## Landing page clown

- Artwork: **clown** sprite by **tgstation contributors**
- Source: [tgstation-operations/infrastructure website sprite](https://github.com/tgstation-operations/infrastructure/blob/6963c530f79c25aa04f3d7a55e087b954f119848/website/src/static/sprites/clown.webp),
  extracted from [tgstation's clown icon](https://github.com/tgstation/tgstation/blob/ef1444885d77a94f38a910ef556554ca2a9fc549/icons/mob/simple/clown_mobs.dmi)
- License: **CC BY-SA 3.0** — [Creative Commons Attribution-ShareAlike 3.0 Unported](https://creativecommons.org/licenses/by-sa/3.0/),
  as documented in [sprites.toml](https://github.com/tgstation-operations/infrastructure/blob/6963c530f79c25aa04f3d7a55e087b954f119848/website/sprites/sprites.toml)
- Repository copy: `sprites/clown.webp`
- Modifications: padded with transparent pixels to 32×32 without resampling the
  original sprite; the page scales and rotates it.

The page's star field and placeholder logo are CSS/text, not reference-site
assets. The clown sprite license does not apply to the wiki sprites below or
the wallpapers, which have their own distinct licenses.

## Link-preview image

- Artwork: `preview.png` (1200×630), a composite generated from assets in this
  directory: the `layer1.webp` background (scriptis, GNU AGPL v3.0), the
  `banners/alert.svg` banner, and the clown, alien, operative and wizard sprites
  (see the sections below for their artists and licenses).
- Modifications: the background is tiled and darkened; sprites are enlarged 6×
  with nearest-neighbor scaling; the banner is rasterized. Because it includes
  CC BY-NC-SA 4.0 and CC BY-SA 3.0 sprites, redistribute the composite under
  those terms (non-commercial, share-alike) with the attributions listed here.

## Landing page favicon

- Artwork: the gator console logo from the repository's own `banners/alert.svg`
  banner (project artwork, not a third-party asset), cropped onto a rounded
  dark square with shortened laser beams
- Source: `banners/alert.svg`
- License: same as this repository
- Repository copies: `favicon.svg`, plus `favicon.ico` (16, 32 and 48 px),
  `favicon-32.png` and `apple-touch-icon.png` (180 px) rendered from it
- Modifications: the fallbacks are rasterized from `favicon.svg` with CairoSVG
  and Pillow.

## Landing page character sprites

- **Narsie** — artwork by **PotatoMasher**; [wiki source](https://wiki.tgstation13.org/File:Narsie.gif); [provided image](https://github.com/user-attachments/assets/c84eccc9-775b-4f0a-996d-f62a18193f43)
- **Xenomorph** — artwork by **WJohnston**; [wiki source](https://wiki.tgstation13.org/File:Alien.png); [provided image](https://github.com/user-attachments/assets/c3955ad9-14d8-4d13-a967-ab7e95af6f03)
- **Nuclear Operative** — artwork by **PotatoMasher**; [wiki source](https://wiki.tgstation13.org/File:Generic_nukesyndie.png); [provided image](https://github.com/user-attachments/assets/89ee354c-4b68-4661-944b-0c88a11a8411)
- **Wizard** — artwork by **PotatoMasher**; [wiki source](https://wiki.tgstation13.org/File:Generic_wizard.png); [provided image](https://github.com/user-attachments/assets/fd8813b9-0dac-47b9-ab8f-40c0070f6bbc)
- License for all four sprites: **CC BY-NC-SA 4.0** — [Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International](https://creativecommons.org/licenses/by-nc-sa/4.0/), as stated for the wiki and its content.
- Repository copies: `sprites/narsie.gif`, `sprites/alien.png`, `sprites/operative.png`, and `sprites/wizard.png`
- Modifications: the clown is padded with transparent pixels to 32×32; other
  sprites are unmodified. Character sprites are displayed at reduced sizes. The
  Narsie GIF retains its animation.

## Landing page space background

- Artwork: **layer1.webp**
- Artist: **scriptis** ([GitHub profile](https://github.com/scriptis))
- Source: [user-provided image attachment](https://github.com/user-attachments/assets/6fedf530-522a-4871-91ad-f098d7fe123b)
- License: **GNU AGPL v3.0** — [GNU Affero General Public License version 3](https://www.gnu.org/licenses/agpl-3.0.html), as specified by the contributor.
- Repository copy: `layer1.webp`
- Modifications: none to the image; tiled and animated diagonally by the page.

## Landing page singularity

- Artist: **Kingfish** ([tgstation wiki profile](https://wiki.tgstation13.org/User:Kingfish))
- Source: [user-provided GIF](https://github.com/user-attachments/assets/3858a45e-ce06-463f-a429-f5ad967531d0)
- License: **CC BY-NC-SA 4.0** — [Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International](https://creativecommons.org/licenses/by-nc-sa/4.0/)
- Repository copy: `sprites/singularity.gif`
- Modifications: none to the GIF; scaled and faded by the page.

## Glory to Nanotrasen

- Artwork: **Glory to Nanotrasen**
- Artist: **partheosis**
- Source: https://www.deviantart.com/partheosis/art/Glory-to-Nanotrasen-547539107
- License: **CC BY-NC 3.0** — [Creative Commons Attribution-NonCommercial 3.0 Unported](https://creativecommons.org/licenses/by-nc/3.0/)
- Repository copy: `wallpapers/glory-to-nanotrasen.jpg`
- Modifications: none. The repository copy is the issue-provided 1920×1080 JPEG.

## Space Station 13 logo

- Artist: **Wirewraith**
- Source: [spacestation13/website logo.svg](https://github.com/spacestation13/website/blob/93ab3c93216adc73ac034ad9e85c2056356a6273/assets/img/logo.svg)
- License: [MIT License](https://github.com/spacestation13/website/blob/93ab3c93216adc73ac034ad9e85c2056356a6273/LICENSE)
- Repository copy: `wallpapers/space-station-13-logo.svg`
- Modifications: none.

Copyright (c) 2022 Space Station 13

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## Nanotrasen logo

- Artist: **LiamLime**
- Source: [Wikimedia Commons: Nanotrasen Logo](https://commons.wikimedia.org/wiki/File:Nanotrasen_Logo.png)
- Original source: [tgstation13.org: NTlogo.png](https://tgstation13.org/wiki/File:NTlogo.png)
- License: **Public domain** — simple text-and-shape logo, as recorded on the
  Commons file page
- Repository copy: `wallpapers/nanotrasen-logo.png`
- Modifications: none.

## SS13 Paradise Ian Shuttle

- Artist: **Wakafanykai123**
- Source: [Wikimedia Commons: SS13-Paradise-IanShuttle.png](https://commons.wikimedia.org/wiki/File:SS13-Paradise-IanShuttle.png)
- License: **CC BY-SA 4.0** — [Creative Commons Attribution-ShareAlike 4.0 International](https://creativecommons.org/licenses/by-sa/4.0/)
- Repository copy: `wallpapers/ss13-paradise-ian-shuttle.png`
- Modifications: browser-captured PNG from the Commons original.
