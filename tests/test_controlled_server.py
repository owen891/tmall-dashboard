"""Single-server lifecycle checks: no browser, live scheduler or production DB."""
import importlib.util
import io
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
PATH = Path(os.environ.get('TMALL_TEST_SERVER_MODULE', ROOT / 'scripts/start_dev_server.py'))
spec = importlib.util.spec_from_file_location('tested_service_entry', PATH)
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)


class ControlledServerTests(unittest.TestCase):
    def setUp(self):
        self.dispatcher=Mock()
        patcher=patch('waitress.task.ThreadedTaskDispatcher',return_value=self.dispatcher)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_default_and_explicit_port(self):
        self.assertEqual(entry.parse_args([]).port, 5000)
        self.assertEqual(entry.parse_args(['--port','8770']).port, 8770)

    def test_rejects_invalid_port(self):
        for value in ['0', '-1', '65536']:
            with self.subTest(value=value), self.assertRaises(SystemExit):
                entry.parse_args(['--port',value])

    def test_unknown_argument_fails(self):
        with self.assertRaises(SystemExit):
            entry.parse_args(['--unknown'])

    def test_waitress_bind_precedes_factory_and_reports_database(self):
        events=[]
        server=Mock()
        server.run.side_effect=lambda:events.append('run')
        def bind(*args,**kwargs):
            events.append('bind')
            self.assertEqual(len(kwargs['sockets']),1)
            return server
        def factory():
            events.append('factory')
            app=Mock();app.config={'DATABASE_PATH':str(ROOT/'fixture.db')};return app
        log=io.StringIO()
        with patch.object(entry,'bind_listener',return_value=Mock()) as listener, patch('waitress.create_server',side_effect=bind):
            self.assertEqual(entry.serve(factory,8770,log),0)
        self.assertEqual(events,['bind','factory','run'])
        self.assertIn('"server": "waitress"',log.getvalue())
        self.assertIn('fixture.db',log.getvalue())
        self.dispatcher.shutdown.assert_called_once()
        server.close.assert_called_once()

    def test_duplicate_bind_cannot_initialize_database(self):
        factory=Mock()
        with patch.object(entry,'bind_listener',side_effect=OSError('address in use')):
            with self.assertRaises(OSError):
                entry.serve(factory,8770,io.StringIO())
        factory.assert_not_called()

    def test_factory_failure_closes_bound_server(self):
        server=Mock()
        with patch.object(entry,'bind_listener',return_value=Mock()), patch('waitress.create_server',return_value=server):
            with self.assertRaisesRegex(RuntimeError,'fixture'):
                entry.serve(Mock(side_effect=RuntimeError('fixture')),8770,io.StringIO())
        server.run.assert_not_called()
        self.dispatcher.shutdown.assert_called_once()
        server.close.assert_called_once()

    def test_real_listener_is_exclusive(self):
        listener=entry.bind_listener(0)
        try:
            with self.assertRaises(OSError):
                duplicate=entry.bind_listener(listener.getsockname()[1])
                duplicate.close()
        finally:
            listener.close()

    def test_shutdown_failure_still_closes_server_and_listener(self):
        server=Mock();listener=Mock()
        app=Mock();app.config={'DATABASE_PATH':str(ROOT/'fixture.db')}
        self.dispatcher.shutdown.side_effect=RuntimeError('shutdown failed')
        with patch.object(entry,'bind_listener',return_value=listener), patch('waitress.create_server',return_value=server):
            with self.assertRaisesRegex(RuntimeError,'shutdown failed'):
                entry.serve(lambda:app,8770,io.StringIO())
        server.close.assert_called_once();listener.close.assert_called_once()

    def test_server_close_failure_still_closes_listener(self):
        server=Mock();listener=Mock()
        server.close.side_effect=RuntimeError('close failed')
        app=Mock();app.config={'DATABASE_PATH':str(ROOT/'fixture.db')}
        with patch.object(entry,'bind_listener',return_value=listener), patch('waitress.create_server',return_value=server):
            with self.assertRaisesRegex(RuntimeError,'close failed'):
                entry.serve(lambda:app,8770,io.StringIO())
        listener.close.assert_called_once()

    def test_constructor_failure_closes_partial_channels_and_listener(self):
        listener=Mock();channel=Mock()
        def fail(*args,**kwargs):
            kwargs['map'][42]=channel
            raise RuntimeError('constructor failed')
        with patch.object(entry,'bind_listener',return_value=listener), patch('waitress.create_server',side_effect=fail):
            with self.assertRaisesRegex(RuntimeError,'constructor failed'):
                entry.serve(Mock(),8770,io.StringIO())
        self.dispatcher.shutdown.assert_called_once();channel.close.assert_called_once();listener.close.assert_called_once()

    def test_run_failure_closes_accepted_channels(self):
        listener=Mock();channel=Mock();server=Mock()
        app=Mock();app.config={'DATABASE_PATH':str(ROOT/'fixture.db')}
        def construct(*args,**kwargs):
            kwargs['map'][43]=channel
            return server
        server.run.side_effect=RuntimeError('run failed')
        with patch.object(entry,'bind_listener',return_value=listener), patch('waitress.create_server',side_effect=construct):
            with self.assertRaisesRegex(RuntimeError,'run failed'):
                entry.serve(lambda:app,8770,io.StringIO())
        channel.close.assert_called_once();listener.close.assert_called_once()


if __name__=='__main__':
    unittest.main(verbosity=2)
