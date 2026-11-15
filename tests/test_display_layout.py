# -*- coding: utf-8 -*-
"""Automation windows must not land on the owner's primary display.

Measured 2026-10-28 on this machine: primary = DISPLAY2 (0,0 2048x1152, work
height 1104), secondary = DISPLAY1 at (2048,-250) 1440x960 with a 912px work
height. Note both the non-zero origin and the negative y: a layout helper that
assumes (0,0)-anchored monitors, or that uses the full bounds instead of the
work area, puts windows under the taskbar or on the wrong screen.
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# append 而非 insert：这两个目录只提供 display_layout，让仓库根目录的包始终
# 优先解析。2026-10-29 之前 scripts/ 下的 utils.py 会据此遮蔽顶层 utils 包。
sys.path.append(os.path.join(ROOT, 'collectors'))
sys.path.append(os.path.join(ROOT, 'scripts'))

import pytest
pytest.importorskip('display_layout', reason='private collectors repo is not installed')

import display_layout as layout  # noqa: E402


def _monitors(*rows):
    return [{'primary': primary, 'work': layout._Rect(work), 'bounds': layout._Rect(bounds)}
            for primary, work, bounds in rows]


PRIMARY = (True, (0, 0, 2048, 1104), (0, 0, 2048, 1152))
SECONDARY_RIGHT = (False, (2048, -250, 1440, 912), (2048, -250, 1440, 960))
SECONDARY_LEFT = (False, (-1440, 0, 1440, 912), (-1440, 0, 1440, 960))


class MonitorTests(unittest.TestCase):
    def test_secondary_work_area_is_used_not_bounds(self):
        with mock.patch.object(layout, 'monitors', lambda: _monitors(PRIMARY, SECONDARY_RIGHT)):
            area = layout.secondary_work_area(fallback=False)
        self.assertEqual(area.as_dict(), {'x': 2048, 'y': -250, 'width': 1440, 'height': 912})

    def test_negative_origin_secondary_is_supported(self):
        with mock.patch.object(layout, 'monitors', lambda: _monitors(PRIMARY, SECONDARY_LEFT)):
            area = layout.secondary_work_area(fallback=False)
        self.assertEqual(area.x, -1440)

    def test_primary_is_never_returned_when_a_secondary_exists(self):
        with mock.patch.object(layout, 'monitors', lambda: _monitors(PRIMARY, SECONDARY_LEFT)):
            self.assertFalse(layout.secondary_work_area(fallback=False).as_dict()['x'] == 0)

    def test_single_monitor_falls_back_to_primary(self):
        with mock.patch.object(layout, 'monitors', lambda: _monitors(PRIMARY)):
            area = layout.secondary_work_area(fallback=False)
            self.assertIsNone(area)
            self.assertEqual(layout.secondary_work_area(fallback=True).as_dict()['width'], 2048)


class PlacementTests(unittest.TestCase):
    def test_placement_centres_inside_the_secondary_work_area(self):
        with mock.patch.object(layout, 'monitors', lambda: _monitors(PRIMARY, SECONDARY_RIGHT)):
            got = layout.placement(1200, 800)
        self.assertEqual(got['monitor'], 'secondary')
        rect = got['rect']
        self.assertEqual(rect['width'], 1200)
        self.assertEqual(rect['height'], 800)
        self.assertGreaterEqual(rect['x'], 2048)
        self.assertLessEqual(rect['x'] + rect['width'], 2048 + 1440)
        self.assertGreaterEqual(rect['y'], -250)
        self.assertLessEqual(rect['y'] + rect['height'], -250 + 912)

    def test_request_larger_than_the_screen_is_clamped(self):
        with mock.patch.object(layout, 'monitors', lambda: _monitors(PRIMARY, SECONDARY_RIGHT)):
            got = layout.placement(1920, 1200)
        self.assertEqual(got['rect']['width'], 1440)
        self.assertEqual(got['rect']['height'], 912)

    def test_window_args_content(self):
        with mock.patch.object(layout, 'monitors', lambda: _monitors(PRIMARY, SECONDARY_RIGHT)):
            args = layout.window_args(1440, 1000)
        self.assertEqual(len(args), 2)
        self.assertTrue(args[0].startswith('--window-position=2048,'))
        self.assertEqual(args[1], '--window-size=1440,912')

    def test_no_monitor_yields_no_args(self):
        with mock.patch.object(layout, 'monitors', lambda: []):
            self.assertEqual(layout.placement()['args'], [])
            self.assertEqual(layout.placement()['monitor'], 'default')


class MoveWindowTests(unittest.TestCase):
    RECT = layout._Rect((2048, -250, 1440, 912))

    def _window(self, **overrides):
        row = {'hwnd': 1, 'pid': 100, 'process': 'chrome',
               'image': r'E:\CloakBrowser-Free-146\browser\chrome.exe',
               'title': 'collector',
               'rect': {'x': 10, 'y': 10, 'width': 800, 'height': 600}}
        row.update(overrides)
        return row

    def test_only_matching_image_path_is_moved(self):
        rows = [
            self._window(hwnd=1, pid=100),
            self._window(hwnd=2, pid=200, image=r'C:\Program Files\Google\Chrome\chrome.exe'),
        ]
        with mock.patch.object(layout, 'windows', lambda: rows), \
                mock.patch.object(layout, '_is_iconic', lambda hwnd: False):
            got = layout.move_windows({'chrome'}, self.RECT, dry_run=True,
                                      image_filter=r'E:\CloakBrowser-Free-146\browser')
        self.assertEqual([row['hwnd'] for row in got['moved']], [1])

    def test_window_already_inside_is_skipped(self):
        rows = [self._window(rect={'x': 2048, 'y': -250, 'width': 1440, 'height': 912})]
        with mock.patch.object(layout, 'windows', lambda: rows), \
                mock.patch.object(layout, '_is_iconic', lambda hwnd: False):
            got = layout.move_windows({'chrome'}, self.RECT)
        self.assertEqual(got['moved'][0]['skipped'], 'already_placed')

    def test_minimized_window_is_left_alone(self):
        rows = [self._window()]
        with mock.patch.object(layout, 'windows', lambda: rows), \
                mock.patch.object(layout, '_is_iconic', lambda hwnd: True):
            got = layout.move_windows({'chrome'}, self.RECT)
        self.assertEqual(got['moved'][0]['skipped'], 'minimized')

    def test_no_candidate_reports_no_windows(self):
        with mock.patch.object(layout, 'windows', lambda: []):
            got = layout.move_windows({'chrome'}, self.RECT)
        self.assertFalse(got['ok'])
        self.assertEqual(got['code'], 'NO_WINDOWS')

    def test_placement_retries_until_the_app_stops_fighting(self):
        # Electron/Chromium restore their saved bounds right after SW_RESTORE,
        # which silently undid the first SetWindowPos (measured at 2304x1459 on
        # a 1440x912 screen), so the rect must be re-applied.
        final = [{'hwnd': 1, 'pid': 100, 'process': 'chrome', 'image': '', 'title': '',
                  'rect': {'x': 2048, 'y': -250, 'width': 1440, 'height': 912}}]
        drifted = [dict(final[0], rect={'x': 2048, 'y': -250, 'width': 2304, 'height': 1459})]
        state = {'n': 0}

        def _windows():
            state['n'] += 1
            return final if state['n'] >= 3 else drifted

        with mock.patch.object(layout, 'windows', _windows):
            ok = layout._set_rect(1, self.RECT, settle=0.0)
        self.assertTrue(ok)
        self.assertGreaterEqual(state['n'], 3)

    def test_placement_gives_up_after_the_attempt_budget(self):
        drifted = [{'hwnd': 1, 'pid': 100, 'process': 'chrome', 'image': '', 'title': '',
                    'rect': {'x': 0, 'y': 0, 'width': 100, 'height': 100}}]
        with mock.patch.object(layout, 'windows', lambda: drifted):
            self.assertFalse(layout._set_rect(1, self.RECT, settle=0.0))


class AutomationGroupTests(unittest.TestCase):
    RECT = layout._Rect((2048, -250, 1440, 912))

    def test_each_group_is_evaluated_independently(self):
        targets = [{'label': 'a', 'processes': ('chrome',), 'image': ''},
                   {'label': 'b', 'processes': ('missingapp',), 'image': ''}]
        row = {'hwnd': 1, 'pid': 100, 'process': 'chrome', 'image': '', 'title': '',
               'rect': {'x': 0, 'y': 0, 'width': 100, 'height': 100}}
        with mock.patch.object(layout, 'windows', lambda: [row]):
            got = layout.move_automation_windows(self.RECT, dry_run=True, targets=targets)
        codes = {group['label']: group['result']['code'] for group in got['groups']}
        self.assertEqual(codes, {'a': 'DRY_RUN', 'b': 'NO_WINDOWS'})
        self.assertTrue(got['ok'])

    def test_nothing_found_is_reported_as_no_windows(self):
        targets = [{'label': 'a', 'processes': ('missingapp',), 'image': ''}]
        with mock.patch.object(layout, 'windows', lambda: []):
            got = layout.move_automation_windows(self.RECT, dry_run=True, targets=targets)
        self.assertFalse(got['ok'])
        self.assertEqual(got['code'], 'NO_WINDOWS')

    def test_default_targets_cover_the_browser_and_the_ai_harness(self):
        with mock.patch.object(layout, 'collector_browser_config',
                               lambda root=None: {'executable': r'E:\b\chrome.exe'}):
            labels = [target['label'] for target in layout.automation_targets()]
        self.assertEqual(labels, ['collector-browser', 'ai-harness'])


class BrowserRuntimePlacementTests(unittest.TestCase):
    CONFIG = {'schema_version': 1, 'executable': r'E:\b\chrome.exe',
              'user_data_dir': r'E:\b\Data', 'host': '127.0.0.1', 'port': 9223,
              'reuse_only': True}

    def test_headful_launch_places_the_window_on_the_secondary_monitor(self):
        import browser_runtime as runtime
        with mock.patch.object(runtime, 'window_args',
                               lambda w=1440, h=1000: ['--window-position=2048,-250',
                                                      '--window-size=1440,912']):
            args = runtime.build_launch_args(self.CONFIG)
        self.assertIn('--window-position=2048,-250', args)
        self.assertIn('--window-size=1440,912', args)
        self.assertNotIn('--headless=new', args)

    def test_headless_launch_needs_no_geometry(self):
        import browser_runtime as runtime
        args = runtime.build_launch_args(self.CONFIG, headless=True)
        self.assertIn('--headless=new', args)
        self.assertFalse([arg for arg in args if arg.startswith('--window-position')])

    def test_display_probe_failure_degrades_to_the_default_size(self):
        import browser_runtime as runtime
        with mock.patch.object(runtime, '_display_layout', side_effect=RuntimeError('boom')):
            self.assertEqual(runtime.window_args(), [])
            args = runtime.build_launch_args(self.CONFIG)
        self.assertIn('--window-size=1440,1000', args)
        self.assertFalse([arg for arg in args if arg.startswith('--window-position')])


if __name__ == '__main__':
    unittest.main()
