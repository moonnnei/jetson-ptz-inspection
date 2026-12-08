"""Independent LAN setup page; Python 3.5, no credentials needed at boot."""
import argparse
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import signal
from socketserver import ThreadingMixIn
import threading
from urllib.parse import urlsplit

from config_store import ConfigStore
from manager import Manager, ManagerError, local_addresses

ROOT = Path(__file__).resolve().parent
ERROR_MESSAGES = {
    'camera_password_required': '请先输入相机密码。',
    'camera_authentication_failed': '相机认证失败，请核对用户名和密码。',
    'camera_unreachable': '无法连接相机，请检查地址、HTTP端口和网络。',
    'camera_http_error': '相机返回异常，请核对HTTP端口和ISAPI支持。',
    'invalid_camera_response': '返回内容不是有效的海康设备信息，请核对相机地址。',
    'camera_redirect_rejected': '相机返回了跳转，请填写实际设备地址。',
    'external_service_not_managed': '端口由原有服务占用，请先按部署说明停止原实例。',
    'stop_services_before_configuration': '请先停止视频和工作台，再修改相机连接配置。',
    'service_stop_unconfirmed': '服务停止尚未确认，请保留当前页面并重试停止。',
    'service_state_uncertain': '现有服务状态未确认，请先尝试停止。',
    'service_start_timeout': '服务启动超时，请检查视频端口、流路径、密码和运行环境。',
    'service_exited_during_start': '服务在启动期间退出，请检查运行程序、模型和连接配置。',
    'service_start_failed': '服务启动失败，请核对运行程序和部署配置。',
    'operation_in_progress': '已有操作正在执行，请等待状态更新。',
}


def message_for(code):
    return ERROR_MESSAGES.get(code, '操作未完成，请检查连接、密码和服务状态。')


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, manager, addresses=None):
        self.manager = manager
        self.addresses = addresses or local_addresses
        self.token = os.urandom(32).hex()
        self.operation_lock = threading.Lock()
        self.operation = dict(active=False, kind=None, status='idle', error=None,
                              message='等待配置或启动服务')
        self.worker = None
        self.closing = False
        HTTPServer.__init__(self, address, Handler)

    def state(self):
        result = self.manager.snapshot()
        with self.operation_lock:
            result['operation'] = dict(self.operation)
        result['csrf_token'] = self.token
        result['network'] = dict(addresses=self.addresses(),
            console_port=self.manager.runtime.get('console_port', 8775),
            setup_port=self.server_address[1])
        return result

    def submit(self, kind, payload):
        with self.operation_lock:
            if self.closing or self.operation['active']:
                return False
            self.operation = dict(active=True, kind=kind, status='running', error=None,
                                  message='正在执行，请稍候')
            self.worker = threading.Thread(target=self.perform, args=(kind, payload))
            self.worker.daemon = True
            self.worker.start()
        return True

    def perform(self, kind, payload):
        try:
            if kind == 'check':
                result = self.manager.check_connection(password=payload.get('password'))
            elif kind == 'start':
                result = self.manager.start(payload['target'], password=payload.get('password'))
            elif kind == 'stop':
                result = self.manager.stop(payload['target'])
            else:
                raise ValueError('unknown operation')
            with self.operation_lock:
                ok = not isinstance(result, dict) or result.get('ok') is not False
                self.operation.update(active=False, status='completed' if ok else 'failed',
                                      error=result.get('error') if isinstance(result, dict) else None,
                                      message='操作完成，请查看服务状态' if ok else message_for(result.get('error')))
                # Only publish manager-controlled, non-secret fields.
                if isinstance(result, dict):
                    self.operation['result'] = result
        except Exception as exc:
            code = str(exc) if isinstance(exc, ManagerError) else type(exc).__name__
            with self.operation_lock:
                self.operation.update(active=False, status='failed',
                    error=code, message=message_for(code))
        finally:
            payload.clear()

    def close_managed(self):
        with self.operation_lock:
            self.closing = True
        if hasattr(self.manager, 'request_shutdown'):
            self.manager.request_shutdown()
        if self.worker:
            self.worker.join(timeout=40)
        self.manager.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *unused):
        # Requests may contain credentials. Never log request bodies/URLs.
        pass

    def setup(self):
        BaseHTTPRequestHandler.setup(self)
        self.connection.settimeout(5)

    def valid_host(self):
        port = self.server.server_address[1]
        names = set(self.server.addresses()) | {'127.0.0.1', 'localhost'}
        bound = self.server.server_address[0]
        if bound != '0.0.0.0':
            names.add(bound)
        return self.headers.get('Host', '') in {name + ':' + str(port) for name in names}

    def reply(self, value, status=200, content_type='application/json; charset=utf-8'):
        raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self.valid_host():
            return self.reply(dict(error='invalid_host'), 403)
        path = urlsplit(self.path).path
        if path == '/api/state':
            return self.reply(self.server.state())
        static = {'/': ('index.html', 'text/html; charset=utf-8'),
                  '/app.js': ('app.js', 'application/javascript; charset=utf-8'),
                  '/style.css': ('style.css', 'text/css; charset=utf-8')}
        if path not in static:
            return self.reply(dict(error='not_found'), 404)
        name, mime = static[path]
        return self.reply((ROOT / name).read_bytes(), content_type=mime)

    def do_POST(self):
        if not self.valid_host():
            return self.reply(dict(error='invalid_host'), 403)
        origin = self.headers.get('Origin')
        if origin is not None and origin != 'http://' + self.headers.get('Host', ''):
            return self.reply(dict(error='cross_origin'), 403)
        token = self.headers.get('X-CSRF-Token', '')
        if not hmac.compare_digest(token, self.server.token):
            return self.reply(dict(error='invalid_token'), 403)
        if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
            return self.reply(dict(error='json_required'), 415)
        if self.headers.get('Transfer-Encoding'):
            return self.reply(dict(error='content_length_required'), 400)
        try:
            length = int(self.headers.get('Content-Length', '-1'))
            if not 0 < length <= 16384:
                return self.reply(dict(error='invalid_body_length'), 413)
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(payload, dict):
                raise ValueError()
            path = urlsplit(self.path).path
            if path == '/api/config':
                with self.server.operation_lock:
                    if self.server.closing or self.server.operation['active']:
                        return self.reply(dict(error='operation_in_progress'), 409)
                    self.server.manager.save_config(payload)
                return self.reply(dict(saved=True))
            allowed = {'/api/check': {'password'}, '/api/start': {'target', 'password'},
                       '/api/stop': {'target'}}
            if path not in allowed:
                return self.reply(dict(error='not_found'), 404)
            if set(payload) - allowed[path]:
                raise ValueError()
            if path != '/api/check' and payload.get('target') not in ('all', 'console', 'preview'):
                raise ValueError()
            if 'password' in payload and (not isinstance(payload['password'], str)
                    or not 1 <= len(payload['password']) <= 256):
                raise ValueError()
            if not self.server.submit(path.rsplit('/', 1)[-1], payload):
                return self.reply(dict(error='operation_in_progress'), 409)
            return self.reply(dict(accepted=True), 202)
        except (ValueError, TypeError, UnicodeError):
            return self.reply(dict(error='invalid_configuration_or_request'), 400)
        except Exception as exc:
            code = str(exc) if isinstance(exc, ManagerError) else type(exc).__name__
            return self.reply(dict(error=code, message=message_for(code)), 409)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-config', required=True)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8780)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('invalid port')
    with open(args.runtime_config, encoding='utf-8') as stream:
        runtime = json.load(stream)
    if args.port in (runtime.get('console_port', 8775), runtime.get('preview_port', 8774)):
        parser.error('setup and runtime ports must differ')
    store = ConfigStore(runtime['settings_path'])
    manager = Manager(runtime, store)
    server = Server((args.host, args.port), manager)
    event = threading.Event()
    signal.signal(signal.SIGTERM, lambda *unused: event.set())
    signal.signal(signal.SIGINT, lambda *unused: event.set())
    server.timeout = .25
    try:
        while not event.is_set():
            server.handle_request()
    finally:
        server.server_close()
        server.close_managed()


if __name__ == '__main__':
    main()
