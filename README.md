# Palm Guard

Better palm rejection on touchpads that don't report pressure or contact size
(such as the PixArt touchpad in the Framework Laptop 13 Pro), **keeping
tap-to-click**.

It has two parts:

- **`plugin/palm-guard.lua`**: a libinput Lua plugin (libinput ≥ 1.30;
  Niri loads plugins). When a touch begins, it decides whether the touch is a
  palm and, if so, marks it with `ABS_MT_TOOL_TYPE = MT_TOOL_PALM`. libinput
  then ignores it completely. A palm touch never becomes a tap, even if it is
  later "released" to move the pointer.
- **`palm-guard`**: a GTK 4 window for drawing the exclusion zones, tuning
  the typing rule and watching touches live. Every touch is drawn where it
  began, coloured by what the plugin would do with it. A yellow ring marks a
  tap that would have clicked. Changing a setting re-colours the touches
  already recorded, so you can see what a new zone would have caught.

## Rules

A new touch is a palm if it begins

1. inside an **exclusion zone**, or
2. less than **N ms after a key press** (modifier keys don't count; the
   default is 700 ms, while libinput's own disable-while-typing stops after
   200–500 ms), or
3. when the touchpad firmware itself says it's a palm.

**Starting point.** On first open, the zones are libinput's own edge zones:
8 mm on the left and right, and 5 % along the top on touchpads taller than
55 mm. All three have *Release on exit* switched on, which is close to how
libinput handles them. Grow or add zones from there. The hatched strips show
libinput's built-in edges, which always stay active: a plugin can only switch
them off by also switching off the palm handling it relies on. So zones can
extend libinput's edges, but not shrink them. A plugin zone over an edge is
also stricter than libinput's own, because libinput lets an edge touch through
when another finger is already down.

Release rules (the touch then moves the pointer, but never taps):

- zones with **Release on exit**: when the touch leaves the zone;
- typing palms: after moving **M mm** (default 8; 0 = never).

## Install (Arch Linux)

The AUR package is in `packaging/aur/`. Installing it:

- puts the app in your launcher (`palm-guard`);
- installs the **default plugin** to `/usr/lib/libinput/plugins/50-palm-guard.lua`,
  which is active after your next login;
- installs a udev rule that lets the logged-in user read **touchpads only**,
  for the live view.

Removing the package removes all of these, plus your tuned plugin in
`/etc/libinput/plugins/` if you installed one. Your settings in
`~/.config/palm-guard` are kept.

### With paru, from GitHub

`palm-guard-git` builds the latest commit on `main`. To install and update it
like an AUR package, add this repository to `/etc/paru.conf`:

```
[palm-guard]
Url = https://github.com/mdibaiee/libinput-plugin-palm-guard
```

Then:

```
# fetch the PKGBUILD repository and install the package
paru -Sy --pkgbuilds palm-guard-git
# later: update it along with everything else
paru -Syu
```

To install once without changing `paru.conf`:

```
# clone the repository
git clone https://github.com/mdibaiee/libinput-plugin-palm-guard
# build and install the -git package
paru -Bi libinput-plugin-palm-guard/packaging/aur-git
```

### From this folder

To build and install the release package locally:

```
# make the source tarball next to the PKGBUILD
make dist
# build the package and install it (asks for sudo)
cd packaging/aur && makepkg -si
```

## Use

1. **Open Palm Guard.** On first open, the zones match libinput's own edges.
2. **Tune.** Rest your hands as you normally do, type in the "Typing test"
   box and watch where your palms land. Draw or adjust zones until the stray
   touches turn red and no yellow rings remain. Changes are saved
   automatically.
3. **Save Plugin.** This writes `~/.config/palm-guard/50-palm-guard.lua` with
   your settings inside (libinput plugins can't read files) and shows the
   commands to install it:
   ```
   # copy the plugin into libinput's plugin folder
   sudo install -Dm644 ~/.config/palm-guard/50-palm-guard.lua /etc/libinput/plugins/50-palm-guard.lua
   # then log out and back in so Niri loads it
   ```
   Your copy in `/etc` replaces the package's default, because libinput reads
   `/etc/libinput/plugins` first and skips a file of the same name in
   `/usr/lib/libinput/plugins`.
4. **Optional: try it without logging out.** This runs the plugin in libinput's
   debug tool against your real devices:
   ```
   # print libinput events, loading plugins from your config folder
   sudo libinput debug-events --verbose --enable-plugins --set-plugin-path ~/.config/palm-guard
   ```
   Look for `palm-guard: touch at … is a palm (zone 1)` and
   `palm detected (tool-palm)`.

### What's kept in `~/.config/palm-guard`

| File | Contents |
|---|---|
| `config.json` | zones and typing settings (saved as you edit) |
| `state.json` | window size, display options, typing-test text, recorded touches |
| `50-palm-guard.lua` | the last plugin you saved |

Reopening the app restores all of it, so you can pick up where you left off.

### Running from source

`./palm-guard` runs the app from this folder. The live view then needs the
udev rule installed by hand; the app's banner shows the commands.

## Limits

- The live view sees only key presses made *in its own window*, which drive
  the typing rule there. The installed plugin sees every keyboard.
- The window always shows raw touches and simulates the plugin. It looks the
  same whether or not the plugin is installed.
- The package's default plugin uses zones sized for a 118 mm wide touchpad
  (libinput's 8 mm edges). On other touchpads, open the app and save your own.
- The rules exist twice: in `plugin/palm-guard.lua` and in
  `palm_guard/engine.py`. Keep them in sync.

## Tests

```
lua5.4 tests/test_plugin.lua     # plugin, in a sandbox that mimics libinput's
python3 -m tests.test_engine     # simulation, config and plugin generation
```

## Publishing to the AUR

`packaging/aur/PKGBUILD` (`palm-guard`) downloads a tagged release; its
checksum is `SKIP` until a release exists. To publish a release: push a
`v0.1.0` tag, then in `packaging/aur` run `updpkgsums` and
`makepkg --printsrcinfo > .SRCINFO`. `packaging/aur-git/PKGBUILD`
(`palm-guard-git`) needs no checksum and can be published as it is.
