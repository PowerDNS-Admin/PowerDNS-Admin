**Legacy.** This guide is no longer updated. A new installation document will replace it.

# Installing PowerDNS-Admin on CentOS 7

```
NOTE: If you are logged in as User and not root, add "sudo", or get root by sudo -i.
```

## Install required packages:
### Install needed repositories:

```
yum install epel-release
yum install https://repo.ius.io/ius-release-el7.rpm https://dl.fedoraproject.org/pub/epel/epel-release-latest-7.noarch.rpm
```

### Install Python 3.6 and tools:
First remove python 3.4 if installed
```
yum remove python34*
yum autoremove
```

```
yum install python3 python3-devel python3-pip
pip3.6 install -U pip
pip install -U virtualenv
```

### Install required packages for building python libraries from requirements.txt file:
```
yum install gcc openldap-devel xmlsec1-devel xmlsec1-openssl libtool-ltdl-devel
```

### Install Node.js and enable Yarn

This legacy guide predates the current frontend toolchain. Install Node.js 20 or newer and enable Corepack as described in the [general installation guide](General.md#frontend-asset-toolchain). Do not install the Yarn Classic package from the old yarnpkg RPM repository.

### Checkout source code and create virtualenv:
NOTE: Please adjust `/opt/web/powerdns-admin` to your local web application directory

```
git clone https://github.com/PowerDNS-Admin/PowerDNS-Admin.git /opt/web/powerdns-admin
cd /opt/web/powerdns-admin
virtualenv -p python3 flask
```

Activate your python3 environment and install libraries:
```
. ./flask/bin/activate
pip install python-dotenv
pip install -r requirements.txt
```

## Running PowerDNS-Admin:
NOTE: The default config file is located at `./powerdnsadmin/default_config.py`. Copy `configs/development.py` and replace `SECRET_KEY` and `SALT` in the copy before starting. Startup refuses a missing, short, or published value. `SECRET_KEY` must be at least 32 characters (`python3 -c 'import secrets; print(secrets.token_hex(32))'`). `SALT` must be the output of `bcrypt.gensalt()` (`python3 -c 'import bcrypt; print(bcrypt.gensalt().decode())'`). Point `FLASK_CONF` at the copy. E.g.
```bash
cp configs/development.py configs/production.py
export FLASK_CONF=../configs/production.py
```

### Create the database schema:
```
export FLASK_APP=powerdnsadmin/__init__.py
flask db upgrade
```

**Also, we should generate asset files:**
```
yarn install --immutable --inline-builds
ln -s ../../node_modules powerdnsadmin/static/node_modules
flask assets build
```

**Now you can run PowerDNS-Admin by command:**
```
./run.py
```

Open your web browser and access to `http://localhost:9191` to visit PowerDNS-Admin web interface. Register an user. The first user will be in Administrator role.

At the first time you login into the PDA UI, you will be redirected to setting page to configure the PDNS API information.

_**Note:**_ For production environment, i would recommend you to run PowerDNS-Admin with gunicorn or uwsgi instead of flask's built-in web server, take a look at WIKI page to see how to configure them.
