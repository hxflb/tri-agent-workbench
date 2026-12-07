"""Fixed desktop accounts; preserve legacy settings and session snapshots."""
from .adapters.base import AuthMode
from .sessions import SessionService, ROLE_FIELDS

NATIVE = {'codex_cli': 'OpenAI · Codex CLI', 'qoder': 'Qoder CLI', 'dsh': 'DeepSeek Harness'}
PREFERENCES = {'label', 'enabled_models', 'models_disabled'}


class LocalAccountService(SessionService):
    def local_route(self, harness):
        mode = AuthMode.ACCOUNT
        if harness == 'codex_cli':
            try:
                self.runtime_manager.auth.resolve(harness, AuthMode.CCSWITCH)
                mode = AuthMode.CCSWITCH
            except (ValueError, OSError):
                pass
        return {'kind': 'native' if mode == AuthMode.ACCOUNT else 'ccswitch',
                'auth_mode': mode, 'provider_id': harness, 'route_id': harness}

    def login_status(self, harness):
        route = self.local_route(harness)
        try:
            profile = self.runtime_manager.auth.resolve(harness, route['auth_mode'])
            adapter = self.runtime_manager.factories[harness]()
            installed = adapter.check_health(profile).ok
            logged_in = installed and adapter.check_auth(profile).ok
            if harness == 'dsh' and logged_in:
                route['kind'] = adapter.login_source(profile)
        except (KeyError, OSError, ValueError, TimeoutError):
            installed = logged_in = False
        return {'logged_in': logged_in, 'installed': installed, 'source': route['kind']}

    def _model_configuration(self):
        local = self.store.local_configuration()
        if local is None:
            old_accounts, old_bindings = super()._model_configuration()
        else:
            old_accounts, old_bindings = local['accounts'], local['bindings']
        accounts, bindings, mapped = {}, {}, {}
        for harness, label in NATIVE.items():
            eligible = [(key, value) for key, value in old_accounts.items()
                        if value.get('harness_id') == harness and value.get('auth_scope') == 'shared'
                        and (value.get('route', {}).get('kind'), value.get('route', {}).get('auth_mode')) in
                        ([('native', 'account'), ('ccswitch', 'ccswitch')] if harness == 'codex_cli' else [('native', 'account')])]
            account_id = 'local-' + harness
            old = eligible[0][1] if eligible else {}
            mapped.update({key: account_id for key, _ in eligible})
            accounts[account_id] = {'label': label, 'enabled_models': [], 'models_disabled': False,
                                    'route_policy': 'follow_live', **{key: old[key] for key in PREFERENCES if key in old},
                                    'route': self.local_route(harness), 'auth_scope': 'shared',
                                    'harness_id': harness, 'home_name': account_id}
        for slot, binding in old_bindings.items():
            account_id = mapped.get(binding.get('account_id'))
            bound = {'slot': slot, 'persona': binding.get('persona', ''), 'account_id': account_id}
            if account_id:
                account = accounts[account_id]
                model = binding.get('model_config', {}).get('model')
                if not account['models_disabled'] and (not account['enabled_models'] or model in account['enabled_models']):
                    bound.update({key: binding[key] for key in ROLE_FIELDS if key in binding})
            bindings[slot] = bound
        return accounts, bindings

    def _persist_configuration(self, bindings, accounts, default_workspace):
        self.store.save_local_configuration(bindings, accounts, default_workspace)

    def save_settings(self, request):
        if not isinstance(request, dict) or set(request) - {'account_preferences', 'bindings', 'personas', 'default_workspace'}:
            raise ValueError('仅支持修改固定本机账户的偏好和角色绑定。')
        if 'account_preferences' in request:
            patches = request['account_preferences']
            known = {'local-' + harness: harness for harness in NATIVE}
            if not isinstance(patches, dict) or not patches or set(patches) - known.keys():
                raise ValueError('不能新增或删除本机账户。')
            for key, patch in patches.items():
                if not isinstance(patch, dict) or set(patch) - PREFERENCES:
                    raise ValueError('不能更换 Harness、服务商或登录方式。')
                if not self.login_status(known[key])['logged_in']:
                    raise ValueError('请先登录对应的本机 Harness。')
            with self.store.lock:
                accounts, _ = self._model_configuration()
                for key, patch in patches.items():
                    accounts[key].update(patch)
                request = {key: value for key, value in request.items() if key != 'account_preferences'}
                request['accounts'] = [dict(account, id=key) for key, account in accounts.items()]
                return super().save_settings(request)
        return super().save_settings(request)

    def create(self, request):
        if 'runtimes' in request and (not isinstance(request['runtimes'], list) or any(
                not isinstance(item, dict) or 'account_id' not in item or set(item) - {*ROLE_FIELDS, 'account_id'}
                for item in request['runtimes'])):
            raise ValueError('新会话只支持绑定本机原生 Harness 账户。')
        return super().create(request)
