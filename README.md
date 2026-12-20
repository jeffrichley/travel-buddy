# cruise

A personal command-line tool that researches cruise deals on vacationstogo.com: it
keeps a local price history, watches for price drops, and chains cruises into longer
trips ("Seattle to Australia, fall 2027"). Not affiliated with vacationstogo.com.

You need your own member login. It's built for one person's light use: it waits 3
seconds between pages and 30 seconds after every 50. Check the site's terms before you
use it.

## Set up

Needs [uv](https://docs.astral.sh/uv/) and [just](https://just.systems/).

```sh
just sync
uv run playwright install chromium
uv run cruise login
```

## Use

```sh
uv run cruise catalog refresh --from 2027-09 --to 2028-02   # fetch prices
uv run cruise journey find --help                           # chain cruises into a trip
uv run cruise watch --help                                  # save a price alert
uv run cruise look                                          # check everything saved
```

`just morning-on` runs `cruise look` daily at 8:00 and notifies you when something
fires (macOS, needs `terminal-notifier`).

Prices, pages and settings stay on your machine, in the app data folder or
`CRUISE_HOME`.

## Develop

`just check` runs the whole gate. The project's words are in [GLOSSARY.md](GLOSSARY.md).

## License

MIT. The coordinates in `ports.toml` are from OpenStreetMap, © OpenStreetMap
contributors, under the [ODbL](https://opendatacommons.org/licenses/odbl/).
