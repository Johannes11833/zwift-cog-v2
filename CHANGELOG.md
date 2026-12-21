# Changelog

## [1.4.0](https://github.com/Johannes11833/zwift-cog-v2/compare/v1.3.0...v1.4.0) (2026-12-21)


### Features

* link to the repository in the status page footer ([#21](https://github.com/Johannes11833/zwift-cog-v2/issues/21)) ([5ca81ce](https://github.com/Johannes11833/zwift-cog-v2/commit/5ca81ce7826302d3c6686db821c2a7faafbea619))
* send notifications for low puck batteries and Zwift sign-in problems ([#24](https://github.com/Johannes11833/zwift-cog-v2/issues/24)) ([f743291](https://github.com/Johannes11833/zwift-cog-v2/commit/f7432918c60635373a541862647f42a0b7a130d4))

## [1.3.0](https://github.com/Johannes11833/zwift-cog-v2/compare/v1.2.0...v1.3.0) (2026-12-19)


### Features

* add an app icon and match the status page to it ([#14](https://github.com/Johannes11833/zwift-cog-v2/issues/14)) ([1f8203f](https://github.com/Johannes11833/zwift-cog-v2/commit/1f8203fb81c66d34c525dbbfaa781afd641d87d0))
* make the status page installable as an app ([#15](https://github.com/Johannes11833/zwift-cog-v2/issues/15)) ([71f68f0](https://github.com/Johannes11833/zwift-cog-v2/commit/71f68f0879a64b9c4a9546203d65e66e8d7560e6))
* show button mapping and Zwift sign-in health on the status page ([#18](https://github.com/Johannes11833/zwift-cog-v2/issues/18)) ([5e4f6e2](https://github.com/Johannes11833/zwift-cog-v2/commit/5e4f6e24d8b6173f5e67685b3c5a3ab9292744cf))


### Bug Fixes

* **deps:** bump the python-packages group with 2 updates ([#19](https://github.com/Johannes11833/zwift-cog-v2/issues/19)) ([fd0c9e3](https://github.com/Johannes11833/zwift-cog-v2/commit/fd0c9e3d102175e46e1c9ee82b1b8c6528528243))
* make the status page work behind nginx and log its LAN address ([#12](https://github.com/Johannes11833/zwift-cog-v2/issues/12)) ([f84083a](https://github.com/Johannes11833/zwift-cog-v2/commit/f84083a99229c08d3ac4a50ed7aa4f7f488b14c2))

## [1.2.0](https://github.com/Johannes11833/zwift-cog-v2/compare/v1.1.0...v1.2.0) (2026-12-18)


### Features

* add a live status page with the bridge's log ([#9](https://github.com/Johannes11833/zwift-cog-v2/issues/9)) ([9d35df7](https://github.com/Johannes11833/zwift-cog-v2/commit/9d35df7b4f3315e4e4bdd10e85f2b0331e54d079))


### Bug Fixes

* remember an expired Zwift sign-in across restarts ([#10](https://github.com/Johannes11833/zwift-cog-v2/issues/10)) ([2d52ddf](https://github.com/Johannes11833/zwift-cog-v2/commit/2d52ddfbf90ba802bd0129f6943222a65195fbbf))

## [1.1.0](https://github.com/Johannes11833/zwift-cog-v2/compare/v1.0.1...v1.1.0) (2026-12-17)


### Features

* unlock the left puck via Zwift and keep a lone right puck awake ([#6](https://github.com/Johannes11833/zwift-cog-v2/issues/6)) ([c16e176](https://github.com/Johannes11833/zwift-cog-v2/commit/c16e1762291834300e19d399b32798f9439b4a44))

## [1.0.1](https://github.com/Johannes11833/zwift-cog-v2/compare/v1.0.0...v1.0.1) (2026-12-17)


### Bug Fixes

* mount the D-Bus directory instead of the socket file ([#3](https://github.com/Johannes11833/zwift-cog-v2/issues/3)) ([fd4035c](https://github.com/Johannes11833/zwift-cog-v2/commit/fd4035cc03df271a40607983f0cd139dcae3bd2d))

## 1.0.0 (2026-12-17)


### Features

* add configuration for right side only connection with always connect mode ([a9dbc30](https://github.com/Johannes11833/zwift-cog-v2/commit/a9dbc308f0647bf47471f6820bef7e7ad88b393b))
* connect pucks only while a trainer app is connected ([ba2f348](https://github.com/Johannes11833/zwift-cog-v2/commit/ba2f3484694f9a95b9d4a1449460b7af31bedfb7))
* handle MyWhoosh keep-alives and drop silent apps ([cc1163b](https://github.com/Johannes11833/zwift-cog-v2/commit/cc1163b6f3a1f23e6bc0b5539cb2a4ffe62c09d2))
* restart the left puck when Zwift's lock kicks in ([f69ff55](https://github.com/Johannes11833/zwift-cog-v2/commit/f69ff5538bc0b4dd5e2bc1f1e3010c3b3ce8f6b1))


### Bug Fixes

* drop stale BlueZ connections to Click pucks on startup ([28be8e5](https://github.com/Johannes11833/zwift-cog-v2/commit/28be8e5ee7ef5dee09a7c1a18f6fc0861c34c8c2))
* less logs on long runs ([c38848e](https://github.com/Johannes11833/zwift-cog-v2/commit/c38848e70beedc8178588f1dbcf93ad4784630aa))
* read the right puck's battery from the standard Battery Service ([ef5a60e](https://github.com/Johannes11833/zwift-cog-v2/commit/ef5a60e622caa3f64ff747e4ddece43e02a2ffc6))
