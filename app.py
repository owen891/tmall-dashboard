import gzip
import hmac
import json
from uuid import uuid4
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen
from urllib.error import HTTPError

from flask import Flask, Response, g, jsonify, redirect, request, send_from_directory
from werkzeug.local import LocalProxy
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
import os
import logging
import time
from db import get_db, get_db_path, init_db
from api.imports_api import imports_bp
from api.overview_api import overview_bp
from api.landing_api import landing_bp
from api.category_analysis_api import category_analysis_bp
from api.goals_api import goals_bp
from api.actions_api import actions_bp
from api.settings_api import settings_bp
from api.lifecycle_api import lifecycle_bp
from api.promotion_api import promotion_bp
from api.wanxiangtai_api import wanxiangtai_bp
from api.market_ranking_api import market_ranking_bp
from api.dmp_api import dmp_bp
from api.period_reviews_api import period_reviews_bp
from api.product_detail_api import product_detail_bp
from api.product_overview_api import product_overview_bp
from api.product_identity_api import product_identity_bp
from api.product_attributes_api import product_attributes_bp
from api.new_product_analysis_api import new_product_analysis_bp
from api.status_api import status_bp
from api.tool_api import tool_bp
from api.alert_rules_api import alert_rules_bp
from api.data_capabilities_api import data_capabilities_bp
from api.page_capabilities_api import page_capabilities_bp
from api.catalog_mutations_api import catalog_mutations_bp
from api.overview_events_api import overview_events_bp
from api.schedules_api import schedules_bp
from api.core_tracking_api import core_tracking_bp
from api.import_scans_api import import_scans_bp
from api.sycm_api import sycm_bp
from api.new_item_api import new_item_bp
from api.collect_api import collect_bp
from api.data_integration_api import data_integration_bp
from api.alerts_api import alerts_bp
from api.goals_legacy_api import goals_legacy_bp
from api.reviews_api import reviews_bp
from api.system_legacy_api import system_legacy_bp
from api.products_legacy_api import products_legacy_bp
from api.overview_legacy_api import overview_legacy_bp
from api.data_legacy_api import data_legacy_bp
from api.misc_legacy_api import misc_legacy_bp
from api.api_response import JsonObjectError
from config import APP_VERSION, Config, DEFAULT_IMPORT_SCAN_INBOX, _sqlite_url, normalize_import_scan_roots
from desktop_runtime import resource_root
from services.application_pages import LEGACY_REDIRECT_PAGES, routable_pages
from services.shop_scope_service import (
    authorize_request_shop,
    current_request_shop_id,
    reject_legacy_single_shop_request,
    require_admin_write,
)
# 获取项目根目录的绝对路径
project_root = resource_root()
demo_root = os.path.join(project_root, 'frontend', 'ui_demo')


# The web client used to call the upstream release API straight from the
# browser. Whenever the host was unreachable that produced a CORS/network
# failure in the console on every page load, which buried real errors during
# debugging. Proxy it here: the browser only ever talks to our own origin, and a
# failed lookup degrades to "no new version" instead of console noise.
_RELEASE_API = 'https://gitcode.com/api/v5/repos/owen891/tmall-dashboard/releases/latest'
_RELEASE_PAGE = 'https://gitcode.com/owen891/tmall-dashboard/releases/latest'
_RELEASE_TTL_SECONDS = 30 * 60
_release_cache = {'checked_at': 0.0, 'payload': None}


def _latest_release():
    """Best-effort upstream release lookup. Never raises, never blocks long."""
    now = time.monotonic()
    if _release_cache['checked_at'] and now - _release_cache['checked_at'] < _RELEASE_TTL_SECONDS:
        return _release_cache['payload']
    payload = None
    try:
        with urlopen(_RELEASE_API, timeout=3) as response:
            body = json.loads(response.read().decode('utf-8'))
        payload = {
            'tag_name': body.get('tag_name') or body.get('name'),
            'html_url': body.get('html_url') or _RELEASE_PAGE,
        }
    except Exception as error:
        # HTTPError owns a response stream even though urlopen never entered
        # the successful-response context manager. Close that stream as well.
        if isinstance(error, HTTPError):
            try:
                error.close()
            except Exception:
                pass  # Release checks remain best-effort even if close fails.
        # Offline, blocked, rate limited or malformed: all the same to us.
        payload = None
    _release_cache.update({'checked_at': now, 'payload': payload})
    return payload


def _database_path_from_uri(uri):
    parsed = urlsplit(str(uri or ''))
    if parsed.scheme != 'sqlite':
        raise ValueError('DATABASE_URL must use sqlite so raw database access stays consistent')
    path = unquote(parsed.path or '')
    if path in {'', '/:memory:', ':memory:'}:
        raise ValueError('DATABASE_URL must reference a file-backed sqlite database')
    # urlsplit keeps a leading slash before Windows drive letters.
    if len(path) >= 3 and path[0] == '/' and path[2] == ':':
        path = path[1:]
    elif path.startswith('/') and not path.startswith('//'):
        # sqlite:///relative.db is relative to the process working directory;
        # four slashes are required for an absolute/UNC-style path.
        path = path[1:]
    return os.path.abspath(path)

def _register_private_blueprints(app):
    """装载部署私有的 API 模块（清单在 data/private_edition.json，公开 checkout 无此文件）。"""
    import json
    from importlib import import_module
    from pathlib import Path
    manifest = Path(__file__).resolve().parent / 'data' / 'private_edition.json'
    try:
        modules = json.loads(manifest.read_text(encoding='utf-8')).get('private_python_modules') or []
    except (OSError, ValueError):
        return
    for dotted in modules:
        module_path = dotted.replace('/', '.').removesuffix('.py')
        try:
            module = import_module(module_path)
        except ImportError:
            continue
        for name in dir(module):
            obj = getattr(module, name)
            if name.endswith('_bp') and hasattr(obj, 'register'):
                app.register_blueprint(obj)



def create_app(config=None):
    # An environment DATABASE_URL must be treated exactly like an explicit
    # factory URI; otherwise the later DATABASE_PATH normalization silently
    # replaces it with the default SQLite file.
    explicit_database_url = bool(
        (config and 'DATABASE_URL' in config)
        or os.environ.get('DATABASE_URL')
    )
    app = Flask(__name__, static_folder=None)
    app.config.from_object(Config)
    app.config.setdefault('MAX_CONTENT_LENGTH', 25 * 1024 * 1024)
    if config:
        app.config.from_mapping(config)
    # Test fixtures historically use the isolated default scope. Production
    # remains on the configured collector shop (deployment-specific).
    if app.config.get('TESTING') and not app.config.get('SHOP_ID'):
        app.config['SHOP_ID'] = 'default'

    if explicit_database_url:
        uri = app.config['DATABASE_URL']
        if not (config and 'DATABASE_URL' in config):
            uri = os.environ.get('DATABASE_URL', uri)
        app.config['DATABASE_URL'] = uri
        app.config['DATABASE_PATH'] = _database_path_from_uri(uri)
    else:
        configured_path = (config or {}).get('DATABASE_PATH') or os.environ.get('TMALL_DB_PATH') or app.config.get('DATABASE_PATH') or get_db_path()
        app.config['DATABASE_PATH'] = os.path.abspath(configured_path)
        app.config['DATABASE_URL'] = _sqlite_url(app.config['DATABASE_PATH'])
    scan_roots = normalize_import_scan_roots(app.config.get('IMPORT_SCAN_ALLOWED_ROOTS'))
    app.config['IMPORT_SCAN_ALLOWED_ROOTS'] = scan_roots
    own_inbox = os.path.normcase(os.path.realpath(os.path.abspath(DEFAULT_IMPORT_SCAN_INBOX)))
    for scan_root in scan_roots:
        normalized_root = os.path.abspath(scan_root)
        if os.path.normcase(os.path.realpath(normalized_root)) == own_inbox:
            os.makedirs(normalized_root, exist_ok=True)
        elif not os.path.isdir(normalized_root):
            app.logger.warning('Configured external import scan root is unavailable: %s', normalized_root)

    app.register_blueprint(status_bp)
    app.register_blueprint(imports_bp)
    app.register_blueprint(overview_bp)
    app.register_blueprint(landing_bp)
    app.register_blueprint(category_analysis_bp)
    app.register_blueprint(goals_bp)
    app.register_blueprint(actions_bp)
    app.register_blueprint(settings_bp)
    app.register_blueprint(lifecycle_bp)
    app.register_blueprint(promotion_bp)
    app.register_blueprint(wanxiangtai_bp)
    app.register_blueprint(market_ranking_bp)
    _register_private_blueprints(app)
    app.register_blueprint(dmp_bp)
    app.register_blueprint(period_reviews_bp)
    app.register_blueprint(product_detail_bp)
    app.register_blueprint(product_overview_bp)
    app.register_blueprint(product_identity_bp)
    app.register_blueprint(product_attributes_bp)
    app.register_blueprint(new_product_analysis_bp)
    app.register_blueprint(tool_bp)
    app.register_blueprint(alert_rules_bp)
    app.register_blueprint(data_capabilities_bp)
    app.register_blueprint(page_capabilities_bp)
    app.register_blueprint(catalog_mutations_bp)
    app.register_blueprint(overview_events_bp)
    app.register_blueprint(schedules_bp)
    app.register_blueprint(core_tracking_bp)
    app.register_blueprint(import_scans_bp)
    app.register_blueprint(sycm_bp)
    app.register_blueprint(new_item_bp)
    app.register_blueprint(collect_bp)
    app.register_blueprint(data_integration_bp)
    app.register_blueprint(alerts_bp)
    app.register_blueprint(goals_legacy_bp)
    app.register_blueprint(reviews_bp)
    app.register_blueprint(system_legacy_bp)
    app.register_blueprint(products_legacy_bp)
    app.register_blueprint(overview_legacy_bp)
    app.register_blueprint(data_legacy_bp)
    app.register_blueprint(misc_legacy_bp)
    init_db(app.config['DATABASE_PATH'])

    @app.before_request
    def reject_malformed_json():
        g._request_start_time = time.time()
        if (request.method in {'POST', 'PUT', 'PATCH', 'DELETE'}
                and request.mimetype == 'application/json'
                and request.get_data(cache=True)):
            from werkzeug.exceptions import BadRequest
            try:
                request.get_json(silent=False)
            except BadRequest:
                from api.api_response import failure
                return failure('VALIDATION_ERROR', '请求体不是合法 JSON', status=422)

    @app.before_request
    def bind_and_authorize_shop_scope():
        denied = authorize_request_shop()
        if denied is not None:
            return denied
        g.shop_id = current_request_shop_id()

    @app.before_request
    def reject_legacy_single_shop_scope_at_app_level():
        # Legacy routes live on separate blueprints, so single-shop scope
        # rejection must be enforced at application scope.
        return reject_legacy_single_shop_request()

    @app.before_request
    def require_lan_authentication():
        remote_addr = request.remote_addr or ''
        # A reverse proxy commonly makes every request appear loopback. Treat
        # forwarded client headers as an external request so the local bypass
        # cannot accidentally become a production authentication bypass.
        forwarded_client = request.headers.get('X-Forwarded-For') or request.headers.get('X-Real-IP')
        loopback = remote_addr in {'127.0.0.1', '::1'} or remote_addr.startswith('127.')
        if loopback and not forwarded_client:
            return None
        username = app.config.get('DASHBOARD_USERNAME')
        password = app.config.get('DASHBOARD_PASSWORD')
        if not username or not password:
            return jsonify({
                'ok': False,
                'code': 'AUTH_CONFIGURATION_REQUIRED',
                'message': '局域网访问需要配置 DASHBOARD_USERNAME 和 DASHBOARD_PASSWORD',
            }), 503
        credentials = request.authorization
        if credentials and hmac.compare_digest(credentials.username or '', username) and hmac.compare_digest(credentials.password or '', password):
            return None
        return jsonify({'ok': False, 'code': 'AUTH_REQUIRED', 'message': '需要认证'}), 401, {
            'WWW-Authenticate': 'Basic realm="tmall-dashboard"',
        }

    @app.before_request
    def require_admin_for_external_mutations():
        if request.method not in {'POST', 'PUT', 'PATCH', 'DELETE'}:
            return None
        # `/api/imports/preview` 曾经也在这里豁免，但它并不是只读接口：
        # ImportService.preview 会把完整原始文件写进 import_previews（BLOB）。
        # 豁免等于给认证用户一个绕过 admin 写保护的持久化入口（AUTH-01），
        # 所以现在它和确认导入一样要求管理写权限。
        public_mutations = {
            '/api/frontend-errors',
        }
        if request.path in public_mutations:
            return None
        return require_admin_write()

    @app.after_request
    def prevent_dashboard_frontend_staleness(response):
        immutable_asset = request.endpoint == 'release_asset' and 'immutable' in response.headers.get('Cache-Control', '')
        if not immutable_asset and (response.mimetype == 'text/html' or request.path == '/' or request.path == '/api/version' or request.path in {
            '/products', '/promotion', '/lifecycle', '/reviews',
            '/data-center', '/settings', '/goals', '/period-review',
        } or request.path.startswith('/assets/')):
            response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            response.headers['Pragma'] = 'no-cache'
            response.headers['Expires'] = '0'
        accepts_gzip = False
        for encoding in (request.headers.get('Accept-Encoding') or '').split(','):
            parts = [part.strip() for part in encoding.lower().split(';')]
            if not parts or parts[0] != 'gzip':
                continue
            quality = next((part[2:].strip() for part in parts[1:] if part.startswith('q=')), None)
            try:
                accepts_gzip = quality is None or float(quality) > 0
            except ValueError:
                accepts_gzip = False
            break
        compressible = response.status_code == 200 and response.content_type.startswith('application/json')
        if accepts_gzip and compressible and response.content_length and response.content_length >= 1024 and not response.headers.get('Content-Encoding'):
            response.set_data(gzip.compress(response.get_data(), mtime=0))
            response.headers['Content-Encoding'] = 'gzip'
            response.headers.add('Vary', 'Accept-Encoding')
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'} and response.status_code < 400:
            # Mutations may affect multiple cached legacy projections; invalidate
            # the process-local cache instead of serving stale post-write data.
            from utils.cache import cache, bump_mutation_generation
            cache.clear()
            # 同时自增库内 generation：其它进程（后台扫描、维护脚本）看不到
            # 这次 cache.clear()，它们要靠 generation 变化来失效自己的缓存键。
            try:
                bump_mutation_generation()
            except Exception:
                # generation 自增失败不应让已经成功的写入返回 5xx；
                # 此时本进程缓存已清空，最坏情况只是其它进程多等一个 TTL。
                logging.getLogger('cache').warning('mutation generation bump failed', exc_info=True)
        # API 请求日志
        if request.path.startswith('/api/'):
            start = getattr(g, '_request_start_time', None)
            if start is not None:
                elapsed = (time.time() - start) * 1000
                level = logging.WARNING if elapsed > 1000 else logging.INFO if elapsed > 200 else logging.DEBUG
                logging.getLogger('api.request').log(level, '%s %s %s %.0fms', request.method, request.path, response.status_code, elapsed)
        return response

    @app.errorhandler(RequestEntityTooLarge)
    def payload_too_large(_error):
        from api.api_response import failure
        return failure('PAYLOAD_TOO_LARGE', '上传文件超过 25 MB 限制', status=413)

    @app.errorhandler(HTTPException)
    def api_http_error(error):
        if not request.path.startswith('/api/'):
            return error
        code = {
            404: 'NOT_FOUND',
            405: 'METHOD_NOT_ALLOWED',
        }.get(error.code, 'HTTP_ERROR')
        message = {
            404: '接口不存在',
            405: '请求方法不被支持',
        }.get(error.code, '请求无法处理')
        from api.api_response import failure
        return failure(code, message, status=error.code or 500)

    @app.errorhandler(JsonObjectError)
    def invalid_json_object(error):
        from api.api_response import failure
        return failure('VALIDATION_ERROR', str(error), status=422)

    @app.errorhandler(Exception)
    def unexpected_error(error):
        if isinstance(error, HTTPException):
            return error
        if app.testing:
            raise error
        # Keep unexpected service failures on the JSON contract. The detailed
        # exception stays in server logs; ordinary users only need a stable
        # retryable response and request id.
        from api.api_response import failure
        request_id = uuid4().hex
        app.logger.exception('Unhandled request failure: %s %s [%s]', request.method, request.path, request_id)
        return failure('INTERNAL_ERROR', '服务暂时不可用，请稍后重试', status=500, request_id=request_id)

    from utils.static_release import ensure_initial_release, read_current, read_release_file, render_release_page, ReleaseUnavailable

    # Installed resources may live in a read-only bundle (_MEIPASS). Releases
    # are persistent application data, alongside the already-selected DB.
    release_root = app.config.get('ASSET_RELEASE_ROOT') or os.environ.get('TMALL_ASSET_RELEASE_ROOT') or os.path.join(os.path.dirname(app.config['DATABASE_PATH']), 'frontend-releases')

    def release_unavailable():
        response = jsonify({'ok': False, 'error': {'code': 'UPDATE_REQUIRED', 'message': '页面资源版本已不可用，请刷新整个页面。'}})
        response.status_code = 410
        response.headers['X-Tmall-Update-Required'] = '1'
        response.headers['Cache-Control'] = 'no-store'
        return response

    def frontend_page(path):
        try:
            # Select once for the entire HTML, never once per asset reference.
            version = ensure_initial_release(demo_root, release_root)
            return Response(render_release_page(release_root, version, path), mimetype='text/html')
        except ReleaseUnavailable:
            return release_unavailable()

    @app.route('/assets/releases/<version>/<path:path>')
    def release_asset(version, path):
        import mimetypes
        import hashlib
        try:
            data = read_release_file(release_root, version, 'assets/' + path)
        except ReleaseUnavailable:
            return release_unavailable()
        response = Response(data, mimetype=mimetypes.guess_type(path)[0] or 'application/octet-stream')
        response.set_etag(hashlib.sha256(data).hexdigest())
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        return response.make_conditional(request)

    @app.route('/')
    def index():
        return frontend_page('overview.html')

    @app.route('/<page>')
    def application_page(page):
        # Legacy paths redirect to the page that replaced them. The map lives in
        # services.application_pages so the capability registry can validate
        # against the same source instead of a second hand-maintained list.
        if page in LEGACY_REDIRECT_PAGES:
            return redirect(LEGACY_REDIRECT_PAGES[page])
        if page not in routable_pages():
            return jsonify({'error': 'page not found'}), 404
        return frontend_page(f'{page}.html')

    @app.route('/products/<product_id>')
    def product_detail_page(product_id):
        return frontend_page('product-detail.html')

    @app.route('/product-detail')
    def product_detail_landing():
        # Deep link with no product id. Serve the shell so the page can explain
        # how to get there instead of answering a bare 404.
        return frontend_page('product-detail.html')

    @app.route('/pages/<path:path>')
    def product_pages(path):
        return frontend_page(path)

    # The catalog is also served at `/`, so relative asset URLs resolve here.
    @app.route('/assets/<path:path>')
    def demo_assets(path):
        resp = send_from_directory(os.path.join(demo_root, 'assets'), path)
        # Compatibility only. Long cache lifetimes belong exclusively to the
        # immutable release route; timestamps on mutable paths are not versions.
        resp.headers['Cache-Control'] = 'no-store'
        return resp

    @app.route('/api/version')
    def app_version():
        data = {
            'name': 'tmall-dashboard',
            'version': APP_VERSION,
            'channel': 'stable',
        }
        # Active UI release id. Pages are served from an immutable snapshot, so a
        # republished UI keeps working — but a tab that is already open stays on
        # the previous assets forever, because its HTML still points at the old
        # release directory and the HTML itself is `no-store`. Reporting the id
        # lets the client notice the swap and offer a reload.
        try:
            data['ui_release'] = read_current(release_root)
        except ReleaseUnavailable:
            data['ui_release'] = None
        # `?release=1` additionally reports the upstream latest release so the
        # browser never has to reach a third-party origin itself.
        if request.args.get('release') == '1':
            data['latest_release'] = _latest_release()
        return jsonify({'ok': True, 'data': data})

    @app.route('/healthz')
    def health_check():
        try:
            with get_db() as connection:
                connection.execute('SELECT 1').fetchone()
        except Exception:
            return jsonify({
                'ok': False,
                'data': {'service': 'tmall-dashboard', 'database': 'unavailable'},
            }), 503
        return jsonify({
            'ok': True,
            'data': {'service': 'tmall-dashboard', 'database': 'ok'},
        })

    if app.config.get('TESTING'):
        @app.route('/api/test/availability/<state>')
        def availability_fixture(state):
            from api.api_response import success
            return success({'state': state}, availability=state)

    return app


_app_instance = None


def get_app():
    """Create the compatibility application only when it is actually used."""
    global _app_instance
    if _app_instance is None:
        _app_instance = create_app()
    return _app_instance


# Preserve ``from app import app`` compatibility without initializing SQLite
# merely because a script imported ``create_app``.
app = LocalProxy(get_app)

if __name__ == '__main__':
    app.run(host='127.0.0.1', port=int(os.environ.get('TMALL_PORT', '5000')), debug=False)
