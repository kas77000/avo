# Phase2

Phase1 (`../Phase1/GUIDE.md`) works end to end, but one step is still done by
a person: copying `phase1-YYYYMMDD.zip` from AB to Nova. Phase2 replaces
that, and the other hand steps around it, with scripts that pass files
through an FTP server.

The work, from `TODO LIST NOVA.txt`:

**Nova (R 3.2.2)** - `Nova/`
- At a set time, gather the files AB needs into one folder (the modified
  files).
- Send that folder to the FTP server.
- Fetch the qatt zip from the FTP server.
- Read that zip and dispatch its files into the data folder.

**AB (Python)** - `AB/`
- A watchdog that makes sure the files needed have arrived.
- Fetch those files from the FTP server onto a share drive.
- Review the single-day qatt extract, plus the day's list of one-line
  (quote-only) stocks.
- Send the qatt zip to the FTP server.
- Port CrossCodeGenerator (R) to Python.

**Others**
- Find out why Australia does not work.
- Dispatch the one-line trades of past markets.

The transfer and the watchdogs are designed in `DESIGN.md` and built in
`AB/` and `Nova/` (2026-12-16); each folder's README says how to install it. The other items get their own design.
