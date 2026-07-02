# Chrome Tab Group Links

Extract URLs from a local Chrome tab group by reading Chrome's session files.

This is useful when you want the links from one named tab group without loading
a Chrome extension. The script snapshots the local `Session_*` files to `/tmp`
before parsing them.

## Usage

```bash
./extract_chrome_tabgroup_links.py --group Vacatures
```

Other formats:

```bash
./extract_chrome_tabgroup_links.py --group Vacatures --format markdown
./extract_chrome_tabgroup_links.py --group Vacatures --format json
./extract_chrome_tabgroup_links.py --group Vacatures --unique
```

If Chrome uses another profile path:

```bash
./extract_chrome_tabgroup_links.py --sessions-dir ~/.config/google-chrome/Profile\ 1/Sessions --group Vacatures
```

The parser depends on Chromium's current `SNSS` session format, so it may need
updates if Chrome changes how session data is stored.
