### API Usage

#### Getting started with docker

1. Run docker image docker-compose up, go to UI http://localhost:9191, at http://localhost:9191/swagger is swagger API specification
2. Click to register user, type e.g. user: admin and password: admin
3. Login to UI in settings enable allow domain creation for users, now you can create and manage domains with admin account and also ordinary users
4. As an Administrator, click the API Keys menu and then "Add Key" to add a new Administrator key.
5. Keep the Base64-encoded API key somewhere safe. It is returned only once and cannot be retrieved again.


#### Accessing the API

PDA has its own API, that should not be confused with the PowerDNS API. Keep in mind that you have to enable PowerDNS API with a key that will be used by PDA to manage it. Therefore, you should use PDA created keys to browse PDA's API, on PDA's adress and port. They don't grant access to PowerDNS' API.

The PDA API consists of two distinct parts:

- The `/pdnsadmin` endpoints manage PDA content (accounts, users, API keys) and also allow domain creation and deletion.
- The `/servers` endpoints proxy queries to the backend PowerDNS API. PDA applies its API-key roles and zone permissions before forwarding a request.

The requests to the API needs two headers:

- The classic 'Content-Type: application/json' is required to all POST and PUT requests, though it's harmless to use it on each call
- The authentication header to provide either the login:password basic authentication or the Api Key authentication.

When you access a `/pdnsadmin` endpoint, you must use Basic authentication:

```bash
# Encode your user and password to base64
$ echo -n 'admin:admin'|base64
YWRtaW46YWRtaW4=
# Use the ouput as your basic auth header
curl -H 'Authorization: Basic YWRtaW46YWRtaW4=' -X <method> <url>
```

When you access a `/servers` endpoint, you must use an API key:

```bash
# Use the already base64 encoded key in your header
curl -H 'X-API-Key: YUdDdGhQM0tMQWV5alpJ' -X <method> <url>
```

The `/sync_domains` endpoint accepts either Basic authentication or an API
key, but the credential must have the Administrator or Operator role.

API authorization always follows the credential sent with the API request.
An existing browser login session does not raise or otherwise change the
credential's privileges.

Password authentication rejects an empty password, including for accounts
with a legacy hash of an empty password. This applies to the GUI login form,
browser and API Basic authentication, and DynDNS. Administrators can identify
affected local accounts on the **Security > Blank Passwords** page and set
new passwords to restore password-based access.

API-key role grants follow these rules:

- Administrators may create or grant Administrator, Operator, and User keys.
- Operators may create or grant Operator and User keys, but never Administrator keys.
- Only Administrators may modify or delete an existing Administrator key.
- Ordinary Users may create only User keys for zones they can access and cannot assign accounts.

Role names must match the stored role spelling exactly. Close spellings that
only match through database collation, such as a different letter case, are
rejected rather than resolved to a privileged role.

API-key list and detail responses contain metadata only. They never contain
the plaintext key or its stored verifier. The plaintext `plain_key` field is
returned exactly once by the create operation.

#### Self-service zone creation

The `allow_user_create_domain` setting enables zone creation for ordinary
Users in both the GUI and API, including automation using User-role API keys.
It is disabled by default. Administrators and Operators may create zones
without enabling this setting.

When enabled, a User may create a new zone through Basic authentication at
`POST /api/v1/pdnsadmin/zones` or a User-role API key at
`POST /api/v1/servers/{server_id}/zones`. New zone names do not have to be
subdomains of, or otherwise related to, the user's or key's existing zones
or accounts. This is expected self-service provisioning behavior: a key
assigned to one zone can also create an unrelated zone while this global
setting is enabled. API-key zone and account assignments govern access to
existing zones; they do not define an allowed namespace for new zones.

New zones remain subject to backend validation and the optional
`deny_domain_override` check. That check does not restrict creation to a
user's or key's existing namespace. Enabling creation does not grant access
to other existing zones or enable zone deletion. Leave
`allow_user_create_domain` disabled if ordinary Users and User-role keys
should only manage their assigned zones.

See the [basic settings reference](wiki/configuration/basic_settings.md).

#### Zone deletion

For Basic-authenticated zone deletion, Administrators and Operators may
remove zones. An ordinary User may remove only an assigned zone and only when
the `allow_user_remove_domain` setting is enabled. Enabling
`allow_user_create_domain` does not enable deletion.

#### Examples

Creating a domain via `/pdnsadmin`:

```bash
curl -L -vvv -H 'Content-Type: application/json' -H 'Authorization: Basic YWRtaW46YWRtaW4=' -X POST http://localhost:9191/api/v1/pdnsadmin/zones --data '{"name": "yourdomain.com.", "kind": "NATIVE", "nameservers": ["ns1.mydomain.com."]}'
```

Creating an API key with the Administrator role (Administrator credentials are required):

```bash
# Create the key
curl -L -vvv -H 'Content-Type: application/json' -H 'Authorization: Basic YWRtaW46YWRtaW4=' -X POST http://localhost:9191/api/v1/pdnsadmin/apikeys --data '{"description": "masterkey","domains":[], "role": "Administrator"}'
```
Example response (save `plain_key` securely):

```json
{
  "accounts": [],
  "description": "masterkey",
  "domains": [],
  "role": {
    "name": "Administrator",
    "id": 1
  },
  "id": 2,
  "plain_key": "aGCthP3KLAeyjZI"
}
```

Terraform can discover the API and PowerDNS versions with a scoped API key.
`GET /servers` returns the localhost ID, and `GET /servers/localhost` returns its
ID and version. Full server metadata and configuration require an Administrator API key.

Getting powerdns configuration (Administrator Key is needed):

```bash
curl -L -vvv -H 'Content-Type: application/json' -H 'X-API-KEY: YUdDdGhQM0tMQWV5alpJ' -X GET http://localhost:9191/api/v1/servers/localhost/config
```

Creating and updating records:

```bash
curl -X PATCH -H 'Content-Type: application/json' --data '{"rrsets": [{"name": "test1.yourdomain.com.","type": "A","ttl": 86400,"changetype": "REPLACE","records": [ {"content": "192.0.2.5", "disabled": false} ]},{"name": "test2.yourdomain.com.","type": "AAAA","ttl": 86400,"changetype": "REPLACE","records": [ {"content": "2001:db8::6", "disabled": false} ]}]}' -H 'X-API-Key: YUdDdGhQM0tMQWV5alpJ' http://127.0.0.1:9191/api/v1/servers/localhost/zones/yourdomain.com.
```

Getting a domain:

```bash
curl -L -vvv -H 'Content-Type: application/json' -H 'X-API-KEY: YUdDdGhQM0tMQWV5alpJ' -X GET http://localhost:9191/api/v1/servers/localhost/zones/yourdomain.com
```

List a zone's records:

```bash
curl -H 'Content-Type: application/json' -H 'X-API-Key: YUdDdGhQM0tMQWV5alpJ' http://localhost:9191/api/v1/servers/localhost/zones/yourdomain.com
```

Add a new record:

```bash
curl -H 'Content-Type: application/json' -X PATCH --data '{"rrsets": [ {"name": "test.yourdomain.com.", "type": "A", "ttl": 86400, "changetype": "REPLACE", "records": [ {"content": "192.0.5.4", "disabled": false } ] } ] }' -H 'X-API-Key: YUdDdGhQM0tMQWV5alpJ' http://localhost:9191/api/v1/servers/localhost/zones/yourdomain.com | jq .
```

Update a record:

```bash
curl -H 'Content-Type: application/json' -X PATCH --data '{"rrsets": [ {"name": "test.yourdomain.com.", "type": "A", "ttl": 86400, "changetype": "REPLACE", "records": [ {"content": "192.0.2.5", "disabled": false, "name": "test.yourdomain.com.", "ttl": 86400, "type": "A"}]}]}' -H 'X-API-Key: YUdDdGhQM0tMQWV5alpJ' http://localhost:9191/api/v1/servers/localhost/zones/yourdomain.com | jq .
```

Delete a record:

```bash
curl -H 'Content-Type: application/json' -X PATCH --data '{"rrsets": [ {"name": "test.yourdomain.com.", "type": "A", "ttl": 86400, "changetype": "DELETE"}]}' -H 'X-API-Key: YUdDdGhQM0tMQWV5alpJ' http://localhost:9191/api/v1/servers/localhost/zones/yourdomain.com | jq
```

### Generate ER diagram

The Compose MySQL service is not published to the host by default. To generate a diagram from the local Compose database, temporarily add this port mapping to the `mysql` service in `docker/docker-compose.yml`:

```yaml
services:
  mysql:
    ports:
      - "3306:3306"
```

Export `SECRET_KEY` and `SALT` first, as described in [Running PowerDNS-Admin on Docker](wiki/install/Running-PowerDNS-Admin-on-Docker.md). Start the stack and connect using the example Compose credentials. On Debian or Ubuntu, the complete command sequence is:

```bash
docker compose -f docker/docker-compose.yml up -d --build
sudo apt-get install graphviz libgraphviz-dev pkg-config default-libmysqlclient-dev build-essential
python -m pip install graphviz mysqlclient ERAlchemy
eralchemy -i 'mysql://pda:changeme@127.0.0.1:3306/pda' -o /tmp/output.pdf
```

Remove the temporary port mapping afterward. Do not publish the database port in a production deployment.
