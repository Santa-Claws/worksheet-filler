# Third-party notices

## Man-Typer portable behavioral engine (MIT)

Source: https://github.com/Santa-Claws/man-typer

Immutable revision: `876e9582e39bb3bd0411a63e6d5dfaac9e830d63`.

`services/writer/vendor/man-typer/src/` contains the five exact, unmodified
portable upstream modules. `services/writer/vendor/man-typer/LICENSE` is the
exact upstream license. SHA-256 checksums and source provenance are recorded in
`services/writer/vendor/man-typer/provenance.json` and verified by the Node tests.
The `writer-tests/engine-upstream-*.test.mjs` files reproduce upstream tests
with only import paths changed and an attribution comment added.

Man-Typer derives from https://github.com/behaviorism/clipboard-typer.
The old reduced planner port from `bbfe8ca5ac4fe1fe5d05eff975e333c5be467e6d`
has been replaced by a wrapper around the actual portable engine. The extension,
icons, manifest, clipboard integration, and browser lifecycle code are not vendored.
See [typing-engine.md](docs/typing-engine.md) for integration and update instructions.

### MIT License

Copyright (c) 2024 Kappa (behaviorism)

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
