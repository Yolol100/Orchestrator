from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def load_dispatch_module():
    path = ROOT / 'scripts' / 'dispatch_nodes.py'
    spec = importlib.util.spec_from_file_location('dispatch_nodes_under_test', path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.registry = json.loads((ROOT / 'config' / 'adapter-registry.json').read_text(encoding='utf-8'))
        self.prompt_registry = json.loads((ROOT / 'config' / 'prompt-technique-registry.json').read_text(encoding='utf-8'))
        self.adapters = {item['id']: item for item in self.registry['adapters']}
        self.registry_fp = hashlib.sha256(canonical(self.registry)).hexdigest()
        os.environ['GH_TOKEN_CONTENTS'] = 'test-token'
        os.environ['GH_TOKEN_PULL_REQUESTS'] = 'test-pr-token'

    def make_node(self, node_id: str, payload: dict, dependencies=None):
        adapter = self.adapters[node_id]
        dispatcher = adapter['dispatcher']
        path = adapter.get('request_file')
        if adapter.get('request_file_pattern'):
            path = adapter['request_file_pattern'].replace('<request_id>', payload['request_id'])
        mode = dispatcher.get('support') if dispatcher.get('support') in {'request_file', 'pull_request'} else 'request_file'
        return {
            'id': node_id,
            'repository': adapter['repository'],
            'owner_skill': adapter['owner_skill'],
            'project_id': adapter['project_id'],
            'workflow': adapter['workflow'],
            'request_file': adapter.get('request_file'),
            'request_file_pattern': adapter.get('request_file_pattern'),
            'result': adapter.get('result'),
            'result_pattern': adapter.get('result_pattern'),
            'artifact_pattern': adapter.get('artifact_pattern'),
            'remote_trigger': adapter.get('remote_trigger'),
            'dependencies': dependencies or [],
            'operation': dispatcher['default_operation'],
            'input_fingerprint': 'b' * 64,
            'dispatcher': dispatcher,
            'invocation': {
                'mode': mode,
                'path': path,
                'base_ref': dispatcher.get('base_ref'),
                'branch_mode': dispatcher.get('branch_mode'),
                'target_branch': dispatcher.get('target_branch'),
                'payload': payload,
            },
        }

    def make_request(self, nodes, order, receipts=None):
        mutating = any(node.get('operation') in {'write', 'publish', 'release'} for node in nodes)
        approval = 'approval_before_write' if mutating else 'autonomous'
        return {
            'schema_version': '1.1',
            'workflow_id': 'WF-ABCDEF123456',
            'id_seed_sha256': 'a' * 64,
            'work_item_id': 'wi-test',
            'generation': 1,
            'idempotency_key': 'c' * 64,
            'registry_fingerprint': self.registry_fp,
            'transport_mode': 'github_app',
            'workflow_state': 'execution_active',
            'runtime_state': 'queued',
            'approval_policy': approval,
            'return_to': 'webactueel-workflow',
            'prompt_strategy': {
                'contract_sha256': self.prompt_registry['prompt_strategy_contract_sha256'],
                'strategy_sha256': 'd' * 64,
                'techniques': ['direct-structured'],
                'research_status': 'not-required',
                'verification': ['check final result against acceptance criteria'],
            },
            'execution_order': order,
            'dependency_receipts': receipts or {},
            'nodes': nodes,
            'recovery': {
                'max_retries': 2,
                'retry_only_transient': True,
                'fail_closed': True,
                'timeout_minutes': 60,
                'rollback_required': mutating,
            },
        }

    def test_validator_and_dependency_wave(self):
        seo = self.make_node('seochecker', {'request_id': 'seo-123', 'url': 'https://example.com'})
        qa = self.make_node('checklist', {'request_id': 'qa-123', 'url': 'https://example.com', 'level': 'quick', 'task_type': 'audit'}, ['seochecker'])
        request = self.make_request([seo, qa], ['seochecker', 'checklist'])
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            request_path = td / 'request.json'
            request_path.write_text(json.dumps(request), encoding='utf-8')
            proc = subprocess.run(['python3', str(ROOT / 'scripts' / 'validate_request.py'), str(request_path)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

            module = load_dispatch_module()
            calls = []
            module.ensure_ephemeral_request = lambda repo, base, branch, path, payload, message: (calls.append((repo, path)) or ('invoked', 'd' * 40))
            old_argv = sys.argv
            try:
                sys.argv = ['dispatch_nodes.py', str(request_path), str(td / 'transport.json')]
                self.assertEqual(module.main(), 0)
            finally:
                sys.argv = old_argv
            transport = json.loads((td / 'transport.json').read_text(encoding='utf-8'))
            statuses = {item['id']: item['status'] for item in transport['nodes']}
            self.assertEqual(statuses['seochecker'], 'invoked')
            self.assertEqual(statuses['checklist'], 'waiting_dependencies')
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], 'Yolol100/seochecker')
            subprocess.run(['python3', str(ROOT / 'scripts' / 'validate_transport_plan.py'), str(request_path), str(td / 'transport.json')], check=True, capture_output=True, text=True)

    def test_prompt_strategy_tampering_fails_closed(self):
        seo = self.make_node('seochecker', {'request_id': 'seo-123', 'url': 'https://example.com'})
        request = self.make_request([seo], ['seochecker'])
        request['prompt_strategy']['techniques'] = ['magic-prompting']
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / 'request.json'
            path.write_text(json.dumps(request), encoding='utf-8')
            proc = subprocess.run(['python3', str(ROOT / 'scripts' / 'validate_request.py'), str(path)], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn('prompt_strategy_unknown_technique', proc.stdout + proc.stderr)

    def test_prompt_strategy_pending_research_fails_closed(self):
        seo = self.make_node('seochecker', {'request_id': 'seo-123', 'url': 'https://example.com'})
        request = self.make_request([seo], ['seochecker'])
        request['prompt_strategy']['research_status'] = 'pending'
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / 'request.json'
            path.write_text(json.dumps(request), encoding='utf-8')
            proc = subprocess.run(['python3', str(ROOT / 'scripts' / 'validate_request.py'), str(path)], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn('prompt_strategy_research_status', proc.stdout + proc.stderr)

    def test_missing_transcription_adapter_fails_before_token_scope(self):
        # The retired transcribe.yml must not be accepted by this dispatcher.
        transcribe = self.make_node('seochecker', {'request_id': 'caption-123', 'url': 'https://www.youtube.com/@Playwrightdev'})
        transcribe.update(id='transcriberen', repository='Yolol100/transcriberen',
                          workflow='.github/workflows/transcribe.yml')
        request = self.make_request([transcribe], ['transcriberen'])
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / 'request.json'
            output = Path(raw) / 'github-output.txt'
            path.write_text(json.dumps(request), encoding='utf-8')
            proc = subprocess.run([
                'python3', str(ROOT / 'scripts' / 'validate_request.py'), str(path),
                '--github-output', str(output),
            ], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn('unknown_repo:transcriberen', proc.stdout + proc.stderr)
            self.assertFalse(output.exists(), 'must fail before emitting token scope')

    def test_retired_wordpress_route_fails_before_token_scope(self):
        wp = self.make_node('seochecker', {'request_id': 'wpconn-123'})
        wp.update(id='wordpressconnector', repository='Yolol100/wordpressconnector', workflow='.github/workflows/wordpress-request.yml')
        request = self.make_request([wp], ['wordpressconnector'])
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / 'request.json'
            output = Path(raw) / 'github-output.txt'
            path.write_text(json.dumps(request), encoding='utf-8')
            proc = subprocess.run(['python3', str(ROOT / 'scripts' / 'validate_request.py'), str(path), '--github-output', str(output)], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn('unknown_repo:wordpressconnector', proc.stdout + proc.stderr)
            self.assertFalse(output.exists(), 'must fail before emitting token scope')

    def test_google_ads_campaign_adapter_is_not_registered(self):
        # Ads plans and API mutations have a separate owner and approval path.
        self.assertNotIn('google-ads', self.adapters)
        unsupported = self.make_node('seochecker', {'request_id': 'ads-guard-123'})
        unsupported.update(
            id='google-ads',
            repository='Yolol100/google-ads-engine',
            owner_skill='google-ads-operator',
            project_id='project-google-ads',
            workflow='.github/workflows/ads-mutate.yml',
        )
        request = self.make_request([unsupported], ['google-ads'])
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / 'request.json'
            output = Path(raw) / 'github-output.txt'
            path.write_text(json.dumps(request), encoding='utf-8')
            proc = subprocess.run(
                ['python3', str(ROOT / 'scripts' / 'validate_request.py'),
                 str(path), '--github-output', str(output)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn('unknown_repo:google-ads', proc.stdout + proc.stderr)
            self.assertFalse(output.exists(), 'unsupported Ads node must not get token scope')

    def test_exact_duplicate_is_ignored(self):
        module = load_dispatch_module()
        payload = {'request_id': 'seo-123', 'url': 'https://example.com'}
        encoded = base64.b64encode((json.dumps(payload) + '\n').encode()).decode()
        module.get_ref_sha = lambda repo, ref: 'a' * 40
        module.try_get_ref_sha = lambda repo, ref: 'a' * 40
        module.get_file = lambda repo, branch, path: {'type': 'file', 'encoding': 'base64', 'content': encoded}
        module.latest_commit_for_path = lambda repo, branch, path: 'f' * 40
        module.create_ref = lambda *args: self.fail('create_ref should not run for duplicate')
        module.put_file = lambda *args: self.fail('put_file should not run for duplicate')
        status, sha = module.ensure_ephemeral_request('Yolol100/seochecker', 'main', 'runtime/test', 'requests/audit.json', payload, 'msg')
        self.assertEqual(status, 'duplicate_ignored')
        self.assertEqual(sha, 'f' * 40)

    def test_elementor_adapter_uses_correlated_request_transport(self):
        payload = {
            'schema_version': '1.0',
            'request_id': 'elementor-123',
            'enabled': True,
            'owner': 'elementor',
            'project_id': 'project-elementor',
            'for': 'controlled runtime proof',
            'task': 'run pinned Elementor QA',
            'why': 'correlate exact request head to child evidence',
            'trigger_when': 'controller requests controlled runtime evidence',
            'do_not_trigger_when': 'production mutation or confidential input',
            'requested_by': 'webactueel-workflow',
            'source_context': {'project_id': 'project-elementor', 'source_set_version': '2026-08-15.2-controlled-runtime-hardened'},
        }
        node = self.make_node('elementorjson', payload)
        request = self.make_request([node], ['elementorjson'])
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            request_path = td / 'request.json'
            request_path.write_text(json.dumps(request), encoding='utf-8')
            proc = subprocess.run(['python3', str(ROOT / 'scripts' / 'validate_request.py'), str(request_path)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            module = load_dispatch_module()
            module.ensure_ephemeral_request = lambda *args: ('invoked', 'd' * 40)
            old_argv = sys.argv
            try:
                sys.argv = ['dispatch_nodes.py', str(request_path), str(td / 'transport.json')]
                self.assertEqual(module.main(), 0)
            finally:
                sys.argv = old_argv
            transport = json.loads((td / 'transport.json').read_text(encoding='utf-8'))
            item = transport['nodes'][0]
            self.assertEqual(item['mode'], 'request_file')
            self.assertEqual(item['workflow'], '.github/workflows/orchestrator-request.yml')
            self.assertEqual(item['request_path'], 'requests/runtime.json')
            self.assertEqual(item['correlation']['result_pattern'], 'results/runtime/<request_id>.json')
            self.assertTrue(transport['temporary_branches'][0]['cleanup_requires_controller_verified_head'])

    def test_cleanup_wordpress_branch_requires_controller_verified_current_head(self):
        path = ROOT / 'scripts' / 'cleanup_runtime_branches.py'
        spec = importlib.util.spec_from_file_location('cleanup_runtime_branches_under_test', path)
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            branch = 'runtime/wf-abcdef123456-g1-wordpressconnector-cccccccc'
            plan = {'workflow_id': 'WF-ABCDEF123456', 'nodes': [{'repository': 'Yolol100/wordpressconnector', 'branch': branch, 'head_sha': 'a' * 40}], 'temporary_branches': [{'repository': 'Yolol100/wordpressconnector', 'branch': branch, 'cleanup_required': True, 'cleanup_requires_controller_verified_head': True}]}
            plan_path = td / 'transport.json'
            plan_path.write_text(json.dumps(plan), encoding='utf-8')
            old_argv = sys.argv
            try:
                sys.argv = ['cleanup_runtime_branches.py', str(plan_path), '--confirm-workflow-id', 'WF-ABCDEF123456']
                with self.assertRaises(SystemExit) as ctx:
                    module.main()
                self.assertIn('missing controller-verified current head', str(ctx.exception))
            finally:
                sys.argv = old_argv
            verified_path = td / 'verified-heads.json'
            verified_path.write_text(json.dumps({f'Yolol100/wordpressconnector:{branch}': 'b' * 40}), encoding='utf-8')
            module.ref_sha = lambda repo, current_branch: 'b' * 40
            deleted = []
            module.gh = lambda method, endpoint: deleted.append((method, endpoint)) or {}
            try:
                sys.argv = ['cleanup_runtime_branches.py', str(plan_path), '--confirm-workflow-id', 'WF-ABCDEF123456', '--verified-heads', str(verified_path)]
                self.assertEqual(module.main(), 0)
            finally:
                sys.argv = old_argv
            self.assertEqual(len(deleted), 1)
            self.assertEqual(deleted[0][0], 'DELETE')

    def test_runtime_scripts_use_current_github_rest_api_version(self):
        for name in ('dispatch_nodes.py', 'cleanup_runtime_branches.py'):
            text = (ROOT / 'scripts' / name).read_text(encoding='utf-8')
            self.assertIn('X-GitHub-Api-Version: 2026-03-10', text)
            self.assertNotIn('X-GitHub-Api-Version: 2022-11-28', text)


if __name__ == '__main__':
    unittest.main()
