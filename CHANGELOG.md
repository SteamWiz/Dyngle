# CHANGELOG

<!-- version list -->

## v3.1.0 (2026-12-31)

### Bug Fixes

- Capture full stdout from commands that exit before flushing (#1)
  ([#15](https://github.com/SteamWiz/Dyngle/pull/15),
  [`de2356f`](https://github.com/SteamWiz/Dyngle/commit/de2356f3644269fd36c5f3945545730a8288e50d))

- Send empty -> input as given and leave Ctrl-C to interactive steps
  ([#16](https://github.com/SteamWiz/Dyngle/pull/16),
  [`8d1e821`](https://github.com/SteamWiz/Dyngle/commit/8d1e8219e05193166f748abb492629a3ef7b23da))

### Chores

- **deps**: Bump the actions group with 4 updates
  ([`29a9be8`](https://github.com/SteamWiz/Dyngle/commit/29a9be8c98d288a6a6867f82a0334c9b686cf414))

### Continuous Integration

- Name the pull-request workflow 'PR Checks'
  ([`7c1e2df`](https://github.com/SteamWiz/Dyngle/commit/7c1e2df7306a33986aadcf41b84d5b9865549dea))

- Pin steamwiz/actions shared workflows to v1.1.0 (#18)
  ([#19](https://github.com/SteamWiz/Dyngle/pull/19),
  [`d58c9d3`](https://github.com/SteamWiz/Dyngle/commit/d58c9d3ce3e43a715eb29dae0d50caf7783d52cc))

- Reference steamwiz/actions@v1
  ([`923ba50`](https://github.com/SteamWiz/Dyngle/commit/923ba501517ff9e3a6855558475842bbd44b8c54))

- Split PR checks from release; read-only PR token, one run per PR
  ([`55353a8`](https://github.com/SteamWiz/Dyngle/commit/55353a8e9184d222c1449444c12ccc001ac3728a))

### Features

- Attach interactive command steps to the terminal (#5)
  ([#17](https://github.com/SteamWiz/Dyngle/pull/17),
  [`91a8780`](https://github.com/SteamWiz/Dyngle/commit/91a87806bd9e48260f5003e046d0a200c6f330fc))

- Pass Dyngle's stdin through to interactive command steps
  ([#16](https://github.com/SteamWiz/Dyngle/pull/16),
  [`8d1e821`](https://github.com/SteamWiz/Dyngle/commit/8d1e8219e05193166f748abb492629a3ef7b23da))


## v3.0.0 (2026-10-02)

### Chores

- MIT license, copyright 2026 Francis Potter
  ([`8adc09c`](https://github.com/SteamWiz/Dyngle/commit/8adc09c12d4abb85a3e95572e07d0b2a383e4b47))

### Documentation

- Replace GitLab examples in VISION.md with GitHub
  ([`7300d01`](https://github.com/SteamWiz/Dyngle/commit/7300d01a202f22a68c396ebeb7b8721b697c22ed))


## v2.17.5 (2026-10-01)

- Initial Release
