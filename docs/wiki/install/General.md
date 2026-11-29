# General Installation

## PowerDNS-Admin Architecture

![PowerDNS-Admin Component Layout](Architecture.png)

A PowerDNS-Admin installation consists of four main components:

-   **PowerDNS-Admin Database:** Stores application data.
-   **PowerDNS-Admin Application Server:** The core application logic.
-   **PowerDNS-Admin Frontend Web Server:** Serves the user interface.
-   **PowerDNS Server:** The DNS server that PowerDNS-Admin manages.

All four components can be installed on a single server. For larger installations or for security purposes, they can be distributed across multiple servers.

## Requirements

-   **Operating System:** A Linux-based system is required. While other systems may work, they are not officially tested or supported.
-   **Python:**
    -   Supported versions: 3.12, 3.13, 3.14
    -   Python 3.11 and earlier are not supported.
    -   Python 3.15 and later are not yet tested or supported.
-   **Database:** PowerDNS-Admin requires its own database, which must be separate from the PowerDNS database. The following databases are supported:
    -   MySQL
    -   PostgreSQL
    -   SQLite
-   **PowerDNS:** A PowerDNS server that will be managed by PowerDNS-Admin.
-   **Node.js:** Required only when building frontend assets outside a container. Use Node.js 20 or newer; CI uses Node.js 24.
-   **Yarn:** Yarn 4 is required for frontend dependencies. The exact version is pinned by the `packageManager` field in `package.json` and is run through Corepack. Use the canonical `yarn` command rather than the `yarnpkg` alias.

## Frontend asset toolchain

After installing Node.js, enable Corepack and build the assets from the repository root:

```bash
corepack enable
yarn install --immutable --inline-builds
ln -s ../../node_modules powerdnsadmin/static/node_modules
flask assets build
```

The committed `.yarnrc.yml` selects Yarn's `node-modules` linker. Do not use Yarn Classic options such as `--pure-lockfile`; Yarn 4 uses `--immutable` for lockfile-validated installs.
