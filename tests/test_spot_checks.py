"""复尺员抽查单：均匀派工、派工结果不随撤回改变、按原单号幂等重试及册空边界。"""
import threading
import time
from collections import Counter

from domain import source_lines, survey_contexts
from runtime.storage import transaction
from tests.setup_case import Scenario


def fill_register(path, houses=64):
    """Give the register its surveyed shape: 64 houses, two confirmed beam-end lines each."""
    with transaction(path) as conn:
        for house in range(houses):
            context = f'CTX-H{house:03d}'
            survey_contexts.register(conn, {
                'code': context, 'building': f'古屋{house:03d}', 'part': 'lintel',
                'phase': 'recording', 'sheet': f'T-{house:03d}', 'district': 'X-COUNTY',
                'seen_day': 80}, 'admin')
            for row in range(2):
                source_lines.register(conn, {
                    'code': f'LINE-H{house:03d}-{row}', 'context': context, 'locale': 'zh',
                    'transcription': f'梁端勘录 {house:03d}-{row}', 'paragraph': row + 1,
                    'source_ref': f'SURVEY-{house:03d}', 'confirmed': 1,
                    'certainty': 0.95, 'context_seen': 1}, 'admin')


class SpotCheckTests(Scenario):
    def test_512_tickets_are_uniform_distinct_and_within_deadline(self):
        fill_register(self.path)
        durations = []
        pairs = Counter()
        lines_seen = Counter()
        for ticket in range(512):
            start = time.perf_counter()
            result = self.call('open-spot-check', {'code': f'SC-{ticket:04d}'}, 'operator')
            durations.append(time.perf_counter() - start)
            lines = [line['line'] for line in result['lines']]
            self.assertEqual(len(lines), 2)
            self.assertNotEqual(lines[0], lines[1])
            pairs[tuple(lines)] += 1
            lines_seen.update(lines)
        self.assertGreaterEqual(sum(1 for duration in durations if duration < 0.008), 487)
        # 连取512次不得总落在同一对（例如第一座屋的两行）
        self.assertLessEqual(max(pairs.values()), 6)
        self.assertLess(pairs[('LINE-H000-0', 'LINE-H000-1')], 4)
        # 每行摊上复尺的机会相同：128行每行期望8次，离群上界留足余量
        self.assertGreaterEqual(len(lines_seen), 124)
        self.assertLessEqual(max(lines_seen.values()), 24)

    def test_retry_with_same_code_never_redispatches(self):
        first = self.call('open-spot-check', {'code': 'SC-1'}, 'operator')
        again = self.call('open-spot-check', {'code': 'SC-1'}, 'operator')
        self.assertEqual(again, first)
        self.assertEqual(len(self.call('browse-spot-check')['items']), 1)

    def test_late_withdrawal_marks_exempt_and_slot_stays_unfilled(self):
        opened = self.call('open-spot-check', {'code': 'SC-1'}, 'operator')
        self.call('withdraw-survey-line', {'code': 'LINE-8', 'if_revision': 1})
        result = self.call('get-spot-check', {'code': 'SC-1'})
        self.assertEqual(result['lines'], [
            {'line': 'LINE-8', 'slot': 1, 'status': 'exempt'},
            {'line': 'LINE-PAINT', 'slot': 2, 'status': 'pending'}])
        self.call('withdraw-survey-line', {'code': 'LINE-PAINT', 'if_revision': 1})
        result = self.call('get-spot-check', {'code': 'SC-1'})
        self.assertEqual([line['status'] for line in result['lines']], ['exempt', 'exempt'])
        self.assertEqual([line['line'] for line in result['lines']],
                         [line['line'] for line in opened['lines']])
        self.assertEqual(len(result['lines']), 2)

    def test_retry_after_late_withdrawal_returns_original_dispatch(self):
        opened = self.call('open-spot-check', {'code': 'SC-1'}, 'operator')
        self.call('withdraw-survey-line', {'code': 'LINE-8', 'if_revision': 1})
        retried = self.call('open-spot-check', {'code': 'SC-1'}, 'operator')
        self.assertEqual(retried, self.call('get-spot-check', {'code': 'SC-1'}))
        self.assertEqual([line['line'] for line in retried['lines']],
                         [line['line'] for line in opened['lines']])

    def test_single_citable_line_dispatches_only_that_line(self):
        self.call('withdraw-survey-line', {'code': 'LINE-8', 'if_revision': 1})
        result = self.call('open-spot-check', {'code': 'SC-1'}, 'operator')
        self.assertEqual(result['lines'], [{'line': 'LINE-PAINT', 'slot': 1, 'status': 'pending'}])

    def test_fully_withdrawn_register_reports_no_lines(self):
        self.call('withdraw-survey-line', {'code': 'LINE-8', 'if_revision': 1})
        self.call('withdraw-survey-line', {'code': 'LINE-PAINT', 'if_revision': 1})
        self.rejected('open-spot-check', {'code': 'SC-1'}, 'no_citable_lines', 'operator')
        self.rejected('get-spot-check', {'code': 'SC-1'}, 'unknown_reference')
        self.assertEqual(self.call('browse-spot-check')['items'], [])

    def test_field_roles(self):
        self.rejected('open-spot-check', {'code': 'SC-1'}, 'forbidden', 'viewer')
        self.call('open-spot-check', {'code': 'SC-1'}, 'operator')
        self.assertEqual(len(self.call('get-spot-check', {'code': 'SC-1'}, role='viewer')['lines']), 2)
        self.assertEqual(self.call('browse-spot-check', role='viewer')['items'][0]['code'], 'SC-1')

    def test_open_validates_body(self):
        self.rejected('open-spot-check', {'code': 'SC-1', 'lucky': 7}, 'unknown_fields', 'operator')
        self.rejected('open-spot-check', {'code': ' bad code '}, 'invalid_field', 'operator')
        self.rejected('open-spot-check', {}, 'missing_field', 'operator')
        self.assertEqual(self.call('browse-spot-check')['items'], [])

    def test_browse_paginates_by_code(self):
        for ticket in range(3):
            self.call('open-spot-check', {'code': f'SC-{ticket}'}, 'operator')
        page = self.call('browse-spot-check', {'limit': 2})
        self.assertEqual([row['code'] for row in page['items']], ['SC-0', 'SC-1'])
        self.assertEqual(page['next'], 'SC-1')
        rest = self.call('browse-spot-check', {'limit': 2, 'after': page['next']})
        self.assertEqual([row['code'] for row in rest['items']], ['SC-2'])
        self.assertIsNone(rest['next'])

    def test_pooled_connections_survive_thread_hopping(self):
        errors = []

        def work(worker):
            try:
                for ticket in range(5):
                    self.call('open-spot-check', {'code': f'SC-T{worker}-{ticket}'}, 'operator')
            except Exception as error:  # noqa: BLE001 - collected and asserted below
                errors.append(error)

        threads = [threading.Thread(target=work, args=(worker,)) for worker in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.call('browse-spot-check', {'limit': 100})['items']), 20)
