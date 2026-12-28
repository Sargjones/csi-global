# Global supply

The Global supply board of [CriticalTO](https://criticalto.ca), live at [global.criticalto.ca](https://global.criticalto.ca).

`csi_scraper.py` runs every six hours in GitHub Actions and writes the two files the page reads.

| Figure | Source | New figures |
|---|---|---|
| Ships through six passages | IMF PortWatch | About weekly |
| World food prices | Food and Agriculture Organization | Monthly |
| Urea, phosphate, European gas | World Bank commodity prices | Monthly |
| Exchange rates | Open Exchange Rates (needs the `OPENEXCHANGERATES_APP_ID` secret) | Daily |
| Ebola | European Centre for Disease Prevention and Control | About weekly |
| Toronto fuel and grocery prices | The Toronto board, `data.criticalto.ca` | Weekly and monthly |

If a source cannot be read, the last good figure stays with its own date. A missing reading is never shown as normal.

The words about each passage and "What to watch" are written by hand in `index.html`. Last checked December 27, 2026.

Files named `csi_data_2026….json` are daily records from the earlier version, which ended in December 2026.
