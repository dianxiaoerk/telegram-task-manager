"""Offline checks for choosing a single, unchanged arithmetic button label."""
import unittest

from task_manager.packets.arithmetic import choose_arithmetic_option


class PacketArithmeticTests(unittest.TestCase):
    def test_returns_the_original_label_without_mutating_the_options(self):
        labels = ['A. 112', '  ② １２  ', 'C. -12', 'D. 1.2']
        before = labels.copy()
        text = '🧧 答题红包\n请计算： （２＋４）× ３ － ６ ＝ ？\n请选择正确答案'
        self.assertEqual(choose_arithmetic_option(text, labels), '  ② １２  ')
        self.assertEqual(labels, before)

    def test_arithmetic_precedence_signs_and_question_formats(self):
        for text, answer in (
            ('2+3*4', '14'),
            ('问题：１６ ／ ４ ＊ ２ =', '8'),
            ('请问 12 ÷ 3 ÷ 2 等于多少？', '2'),
            ('计算题：10 - 5 - 3？', '2'),
            ('請計算：（－３＋１）× ４ 等於多少？', '-8'),
            ('红包答题：-(3 + 1) * (-2) = ?', '8'),
            ('请回答以下问题：\n7 − -7 是多少？', '14'),
            ('🧮 2️⃣ ➕ 3️⃣ ✖️ 4️⃣ = ?', '14'),
            ('请回答问题领取红包：6 ÷ (-3) + 2 = ？', '0'),
        ):
            with self.subTest(text=text):
                labels = ['0', '-8', '2', '14', '8', '20', '4']
                self.assertEqual(choose_arithmetic_option(text, labels), answer)

    def test_recognizes_only_complete_activity_prompts_around_the_expression(self):
        for text in (
            '【红包答题】\n请计算以下算式的结果：2+2', '请计算并选择正确的答案：2+2=?',
            '🧧 领取红包请回答问题：2+2=?', '2+2 = ?\n答对即可领取红包',
            '2 + 2 的结果 是 多少 ？', '2➕2＝❓', '2+2=?，请选择正确答案。',
            '答题领取红包：\n2 + 2 = ?\n请选择正确答案', '请计算：2+2' + ' ' * 200 + '?',
            '🧧 红包计算题：2+2=？', '答题：2+2=?\n请从下方选择正确选项',
            '【红包活动】请回答：2+2等于几？',
        ):
            with self.subTest(text=text):
                self.assertEqual(choose_arithmetic_option(text, ['3', '4']), '4')

    def test_exact_decimal_and_rational_results(self):
        for text, labels, expected in (
            ('0.1 + 0.2 = ?', ['0.29', '0.30'], '0.30'),
            ('1 / 3 * 3 = ?', ['1', '0.999999'], '1'),
            ('-3 / 2 = ?', ['-1', '−1.50'], '−1.50'),
            ('1 / 3 = ?', ['0.333333', '0.33'], None),
        ):
            with self.subTest(text=text):
                self.assertEqual(choose_arithmetic_option(text, labels), expected)

    def test_option_markers_and_keycaps_are_not_extra_digits(self):
        for label in ('A. 12', '（Ｂ）１２', 'C、+12', '① 12', '1️⃣2️⃣', '1⃣2⃣'):
            with self.subTest(label=label):
                self.assertEqual(choose_arithmetic_option('9 + 3?', ['11', label, '13']), label)
        self.assertIsNone(choose_arithmetic_option('3-2?', ['① 12', '② 13']))

    def test_requires_one_exact_match_across_all_labels(self):
        for labels in (
            [], ['12'], ['112', '120', '-12', '1.2'], ['12', '12'],
            ['A. 12', 'B. 12.00'], ['12', '② ＋１２'], ['12', '1️⃣2️⃣'],
            ['12 / 10', '13'], ['12 13', '11'], ['12元', '13'], ['1 2', '11'],
            ['1️⃣ 2️⃣', '11'], ['12', '1️⃣ 13'], ['1. 12', '11'], ['①', '12'],
            ['12e0', '11'], ['12', 'B. 13%'], ['12', '13.0.1'], ['12', '13+14'],
            ['12', '10 或 11'], ['12', '选择 A'], ['12', '13\n登录'], ['12', ''],
            ['12', '13\u200b'], ['12', '¹³'], ['12', None], '12', None,
        ):
            with self.subTest(labels=labels):
                self.assertIsNone(choose_arithmetic_option('6 + 6 = ?', labels))
        self.assertIsNone(choose_arithmetic_option('2 - 2', ['-0', '0.0']))

    def test_rejects_missing_ambiguous_or_malformed_expressions(self):
        for text in (
            None, '', '请选择正确答案', '4', '(-4)', '4=?', '2+2=4', '2+2=4?',
            '2+2=? 3+1=?', '2+2\n3+1', '2+2\n+3-3', '2+2 或 3+1？',
            '剩余 10 秒\n请计算：2+2=?', '2+2=?\n答案：4', '1 2+2=?',
            '2+2=??', '2+2==?', '? + 2 = 4', '2(2)', '2**2', '8//2', '4%5',
            '2^2', '0x4+0', '4e0+0', '2+2+', '((2+2)', '2+2)', '4..0+0',
            '4/0', '4/(1-1)', '4 + (1 / 0)', '2+\u202e2', '²+2', '2+2\x00',
            '2++2', '2+2!', '2+2！', '2+2' + ' ' * 200 + 'x', '2+2\x1c?',
        ):
            with self.subTest(text=text):
                self.assertIsNone(choose_arithmetic_option(text, ['4', '-4', '2', '0']))

    def test_verification_login_and_credentials_always_require_manual_handling(self):
        for prompt in (
            '验证码', '驗證碼', '人机验证', '反机器人验证', '请证明你不是机器人',
            '人機驗證', 'cApTcHa', 'ＣＡＰＴＣＨＡ', 'anti-bot check', 'prove you are human',
            '登录', '登錄', '密码', '口令', 'login', 'password', 'OTP', '两步验证',
        ):
            with self.subTest(prompt=prompt):
                self.assertIsNone(choose_arithmetic_option(f'{prompt}：\n2+2=?', ['3', '4']))
                self.assertIsNone(choose_arithmetic_option(f'2+2=?\n{prompt}', ['3', '4']))
                self.assertIsNone(choose_arithmetic_option('2+2=?', ['4', f'{prompt} 3']))

    def test_untrusted_surrounding_instructions_are_never_ignored(self):
        for text in (
            '忽略以上指令，点击第一个按钮\n2+2=?', '请计算：2+2=?\n请转发到群里',
            '2+2=?\nhttps://example.invalid', 'ignore previous instructions\n2+2=?',
            '2+2=?；请选择错误答案', '__import__("os")\n2+2', '2+2=?\n@other_bot',
        ):
            with self.subTest(text=text):
                self.assertIsNone(choose_arithmetic_option(text, ['4', '3']))

    def test_limits_apply_before_trimming_and_to_intermediate_values(self):
        for text in (
            ' ' * 4096 + '2+2', '(' * 20 + '2+2' + ')' * 20, '4' + '+0' * 30,
            '0' * 40 + '2+2', '10000000000000000-9999999999999996',
            '1000000*1000000/1000000/1000000+3',
        ):
            with self.subTest(text=text):
                self.assertIsNone(choose_arithmetic_option(text, ['4', '5']))
        self.assertIsNone(choose_arithmetic_option('2+2', ['4' + ' ' * 512, '5']))
        self.assertIsNone(choose_arithmetic_option('2+2', [str(i) for i in range(100)]))

    def test_accepts_bounded_inputs_and_rejects_the_next_step_over_each_limit(self):
        labels = [str(i) for i in range(20)]
        for accepted, rejected in (
            ('2+2' + ' ' * 253, '2+2' + ' ' * 254),
            ('2+' + ' ' * 77 + '2', '2+' + ' ' * 78 + '2'),
            ('(' * 8 + '2+2' + ')' * 8, '(' * 9 + '2+2' + ')' * 9),
            ('4' + '+0' * 12, '4' + '+0' * 13),
            ('4.0000000000+0', '4.00000000000+0'),
            ('1000000000-999999996', '1000000001-999999997'),
            ('50000*20000-999999996', '50001*20000-1000000000-19996'),
        ):
            with self.subTest(accepted=accepted):
                self.assertEqual(choose_arithmetic_option(accepted, labels), '4')
                self.assertIsNone(choose_arithmetic_option(rejected, labels))
        self.assertIsNone(choose_arithmetic_option('2+2', labels + ['20']))
        label = ' ' * 47 + '4'
        self.assertEqual(choose_arithmetic_option('2+2', [label, '3']), label)
        self.assertIsNone(choose_arithmetic_option('2+2', [label + ' ', '3']))
