# Homebrew Tap Formula for `c2blood`

[c2blood.rb](c2blood.rb) installs the prebuilt standalone `c2blood` binary from GitHub Releases for the three platforms supported by Blood 0.0.28:

- macOS Apple Silicon (`macos-arm64`)
- Linux x86_64 (`linux-x86_64`)
- Linux ARM64 (`linux-arm64`)

## Publishing to a Homebrew tap

1. Create a public GitHub repository named `Steven-N/homebrew-tap` with a `Formula/` directory.
2. Push a release tag (for example `v0.1.0-rc.2`) to `Steven-N/c2blood` so `.github/workflows/release.yml` builds and publishes the release tarballs and `SHA256SUMS`.
3. Download `SHA256SUMS` from the GitHub Release and update `version` and the three `sha256` entries in `c2blood.rb`:
   - `c2blood-<version>-macos-arm64.tar.gz`
   - `c2blood-<version>-linux-arm64.tar.gz`
   - `c2blood-<version>-linux-x86_64.tar.gz`
4. Copy the updated formula to `Formula/c2blood.rb` in `Steven-N/homebrew-tap`, commit, and push.

## Installing from the tap

```sh
brew tap Steven-N/tap
brew install c2blood
```

Or in a single command:

```sh
brew install Steven-N/tap/c2blood
```

## Verifying the formula

```sh
brew audit --strict Steven-N/tap/c2blood
brew test Steven-N/tap/c2blood
c2blood doctor
```

`c2blood` requires Blood 0.0.28 and Clang on `PATH` (or via `C2BLOOD_BLOOD` / `C2BLOOD_CLANG`) to compile and check generated Blood packages.
