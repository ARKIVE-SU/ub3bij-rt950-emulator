# Contributing

Thank you for helping. Bug reports with a screenshot and the `renode.log` of the run are the most useful thing you
can send; so are corrections to the hardware facts in [docs/hardware.md](docs/hardware.md).

## Licence of contributions

By contributing you agree that your code is released under [0BSD](LICENSE) and your documentation and pictures under
[CC0 1.0](LICENSES/CC0-1.0.txt), like the rest of the project.

## Rules that keep the project free

- **Write it yourself.** Do not paste code from projects under other licences (GPL, PolyForm, proprietary). Facts are
  fine — a register address, a pin, a protocol format — and should be credited in [PROVENANCE.md](PROVENANCE.md) in
  the same pull request.
- **No firmware, dumps or vendor PDFs** in the repository. Link to them.
- Code taken from a permissively licensed project (MIT, BSD, Apache-2.0) keeps its notice in the file and gets a row
  in PROVENANCE.md.

## Before a pull request

1. `python emu/regress.py` with the firmware you have — every case must stay identical, or explain why a screen
   changed (and update the reference with `--save`).
2. Every model file starts with a comment: what it models, where the facts came from, its monitor commands.
3. New monitor commands go into the reference table in [docs/user-guide.md](docs/user-guide.md).

Discussion in English or Russian.
