"""HTTPS peer and API probes for the disposable GitHub profiles deployment gate."""
import argparse
import base64
import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import tempfile
import time
import uuid


def prepare(work):
    manifest = {}
    for index, name in enumerate(('north', 'south'), 1):
        checkout = work / name
        subprocess.run(['git', 'init', '-q', '-b', 'main', checkout], check=True)

        def commit(content):
            (checkout / 'sample.txt').write_text(content + '\n')
            subprocess.run(['git', '-C', checkout, 'add', 'sample.txt'], check=True)
            subprocess.run(['git', '-C', checkout, '-c', 'user.name=Fixture', '-c',
                            'user.email=fixture@example.invalid', 'commit', '-qm', content], check=True)
            return subprocess.check_output(['git', '-C', checkout, 'rev-parse', 'HEAD'], text=True).strip()

        base = commit(name + ' baseline')
        subprocess.run(['git', '-C', checkout, 'switch', '-qc', 'candidate'], check=True)
        head = commit(name + ' candidate')
        manifest[name] = dict(id=100+index, installation=200+index, app=300+index,
                              slug='fixture/'+name, base=base, head=head)
        key = work / 'keys' / name
        subprocess.run(['openssl', 'genrsa', '-out', key, '2048'], check=True)
        subprocess.run(['openssl', 'pkey', '-in', key, '-pubout', '-out', work/'public'/(name+'.pem')], check=True)
        (work/'webhooks'/name).write_text(secrets.token_hex(32))
        key.chmod(0o600)
        (work/'webhooks'/name).chmod(0o600)
    (work/'public'/'repos.json').write_text(json.dumps(manifest))


def decode64(value):
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


def peer(public, tls, repos, port):
    grants = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            for name, repo in repos.items():
                if self.path != f"/app/installations/{repo['installation']}/access_tokens":
                    continue
                try:
                    scheme, jwt = self.headers['Authorization'].split()
                    header, payload, signature = jwt.split('.')
                    claims = json.loads(decode64(payload))
                    assert scheme == 'Bearer' and json.loads(decode64(header))['alg'] == 'RS256'
                    assert claims['iss'] == repo['app'] and claims['iat'] <= time.time() < claims['exp']
                    assert body['repository_ids'] == [repo['id']]
                    assert body['permissions'] == dict.fromkeys(('issues','pull_requests','checks','contents','metadata'), 'read')
                    with tempfile.NamedTemporaryFile() as sig:
                        sig.write(decode64(signature))
                        sig.flush()
                        subprocess.run(['openssl', 'dgst', '-sha256', '-verify', public/(name+'.pem'),
                                        '-signature', sig.name], input=f'{header}.{payload}'.encode(),
                                       capture_output=True, check=True)
                except (AssertionError, ValueError, KeyError, subprocess.CalledProcessError):
                    return self.reply(403, {'message':'invalid test installation request'})
                token = secrets.token_urlsafe(32)
                grants[token] = name
                return self.reply(201, {'token':token})
            self.reply(404, {})

        def do_GET(self):
            name = grants.get(self.headers.get('Authorization', '').removeprefix('Bearer '))
            if name is None:
                return self.reply(403, {})
            repo = repos[name]
            identity = {'id':repo['id'], 'full_name':repo['slug']}
            path = '/repos/' + repo['slug']
            if self.path == path:
                return self.reply(200, identity)
            if self.path == path + '/pulls/1':
                return self.reply(200, {'id':1000+repo['id'], 'number':1, 'state':'open', 'title':name,
                    'updated_at':'2026-01-01T00:00:00Z', 'merged':False,
                    'base':{'repo':identity, 'ref':'main', 'sha':repo['base']},
                    'head':{'repo':identity, 'ref':'candidate', 'sha':repo['head']}})
            self.reply(404, {})

    httpd = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tls/'fullchain.pem', tls/'privkey.pem')
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    httpd.serve_forever()


def exercise(args, repos):
    trust = ssl.create_default_context(cafile=args.public/'ca.pem')

    def post(path, body, headers, status=200):
        conn = http.client.HTTPSConnection('127.0.0.1', args.port or 8443, context=trust, timeout=5)
        try:
            conn.request('POST', path, json.dumps(body).encode(), {'Content-Type':'application/json', **headers})
            response = conn.getresponse()
            result = json.load(response)
            assert response.status == status, (path, response.status, result)
            return result
        finally:
            conn.close()

    def operator(action, **body):
        token = (args.tokens/'operator.token').read_text().strip()
        return post('/v1/community/'+action, body,
                    {'Authorization':'Bearer '+token, 'Idempotency-Key':uuid.uuid4().hex})

    if args.mode == 'submit':
        deadline = time.monotonic() + 20
        while True:
            ingress = http.client.HTTPSConnection('127.0.0.1', args.port or 8443, context=trust, timeout=3)
            try:
                ingress.request('GET', '/ready')
                if json.load(ingress.getresponse())['ready']:
                    break
            except (ConnectionRefusedError, ConnectionResetError):
                pass
            finally:
                ingress.close()
            if time.monotonic() >= deadline:
                raise RuntimeError('The TLS ingress did not become ready')
            time.sleep(0.5)

    for name, repo in repos.items():
        if args.mode == 'submit':
            token = secrets.token_urlsafe(40)
            (args.tokens/(name+'.token')).write_text(token)
            operator('project-create', project=name, admin='owner', token_sha256=hashlib.sha256(token.encode()).hexdigest())
            operator('service-save', id=name, kind='github', protocol='github-app/v1', version='1',
                     config_ref=name, credential_ref=name, capacity=1, previous=0)
            operator('service-grant', project=name, service=name, actor='repository-sync', capacity=1, active=True, previous=0)
            body = {'action':'opened', 'repository':{'id':repo['id']}, 'installation':{'id':repo['installation']},
                    'pull_request':{'number':1}}
            headers = {'X-GitHub-Event':'pull_request', 'X-GitHub-Delivery':'same-delivery-across-projects'}
            for signer in repos:
                signature = hmac.new((args.hooks/signer).read_bytes(), json.dumps(body).encode(), hashlib.sha256)
                headers['X-Hub-Signature-256'] = 'sha256=' + signature.hexdigest()
                result = post('/hooks/github', body, headers, 202 if signer == name else 403)
                if signer == name:
                    assert result == {'state':'pending', 'duplicate':False}, result
                    assert post('/hooks/github', body, headers, 202) == {'state':'pending', 'duplicate':True}
            continue

        token = (args.tokens/(name+'.token')).read_text().strip()
        deadline = time.monotonic() + 35
        while True:
            status = post(f'/v1/p/{name}/github-status', {}, {'Authorization':'Bearer '+token})
            grant, = operator('project-status', project=name)['grants']
            if (status['objects'] and status['deliveries'] and grant['connection']
                    and all(row['state']=='done' for row in status['deliveries'])):
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{name} failed to reconcile: {status['deliveries']}")
            time.sleep(0.5)
        obj, = status['objects']
        delivery, = status['deliveries']
        snapshot = obj['snapshot']
        assert (obj['repo'], obj['kind'], obj['number']) == (repo['id'], 'pr', 1) and obj['checked']
        assert (delivery['repo'], delivery['installation'], delivery['delivery']) == (
            repo['id'], repo['installation'], 'same-delivery-across-projects')
        assert snapshot['repo'] == repo['slug'] and snapshot['installation'] == repo['installation']
        assert snapshot['repository_route']['service'] == name
        assert (snapshot['base_sha'], snapshot['head_sha']) == (repo['base'], repo['head'])
        assert grant['service'] == name and grant['connection']['outcome'] == 'ok', grant['connection']
        print(f"{name} repository {repo['id']}, base {repo['base']}, head {repo['head']}, delivery done")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('prepare','peer','submit','verify'))
    parser.add_argument('--work', type=Path)
    parser.add_argument('--public', type=Path, default=Path('/fixture/public'))
    parser.add_argument('--tls', type=Path, default=Path('/fixture/tls'))
    parser.add_argument('--hooks', type=Path, default=Path('/run/github-webhooks'))
    parser.add_argument('--tokens', type=Path, default=Path('/tmp'))
    parser.add_argument('--port', type=int)
    args = parser.parse_args()
    os.umask(0o077)
    if args.mode == 'prepare':
        prepare(args.work)
    else:
        repos = json.loads((args.public/'repos.json').read_text())
        if args.mode == 'peer':
            peer(args.public, args.tls, repos, args.port or 443)
        else:
            exercise(args, repos)
