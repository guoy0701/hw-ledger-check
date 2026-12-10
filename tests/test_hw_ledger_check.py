import datetime as dt
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import hw_ledger_check as H  # noqa: E402

DEMO = os.path.join(ROOT, 'examples', 'ledger_demo.csv')
TODAY = dt.date(2026, 12, 11)


def run(path, **kw):
    hm, rows = H.read_rows(path)
    return rows, H.check_rows(rows, TODAY, hm=hm, **kw)


def write_csv(text):
    f = tempfile.NamedTemporaryFile('w', suffix='.csv', delete=False, encoding='utf-8')
    f.write(text)
    f.close()
    return f.name


HEAD = '环节,批次编码,时间,危险废物名称,危险废物类别,危险废物代码,数量,计量单位,容器/包装编码,容器/包装类型,容器/包装数量,设施编码,经办人,去向,关联批次,接收单位,许可证编号,转移联单编号,利用处置方式\n'


class TestLaw(unittest.TestCase):
    def test_fine_bands(self):
        self.assertEqual(H.fadian_fine(5), '20 万～200 万元')
        self.assertEqual(H.fadian_fine(8), '20 万～200 万元')
        for i in (1, 2, 3, 4, 6, 7, 9, 10, 11):
            self.assertTrue(H.fadian_fine(i).startswith('5 万～20 万元'))
        self.assertEqual(len(H.FADIAN_1175), 11)
        self.assertEqual(set(H.OLD_112), set(H.FADIAN_1175))


class TestClassify(unittest.TestCase):
    def test_thresholds(self):
        self.assertEqual(H.classify({2024: 9.99})[0], '登记管理')
        self.assertEqual(H.classify({2024: 10})[0], '简化管理')
        self.assertEqual(H.classify({2024: 100})[0], '重点监管')
        self.assertEqual(H.classify({2024: 1}, self_dispose=True)[0], '重点监管')

    def test_recent_three_years_max(self):
        # 2022 的 150 t 不在近 3 年里
        cat, q, _ = H.classify({2022: 150, 2023: 5, 2024: 12, 2025: 3})
        self.assertEqual((cat, q), ('简化管理', 12))

    def test_deadlines(self):
        d = H.deadlines('重点监管', TODAY)
        self.assertEqual(d[0], (dt.date(2026, 12, 15), '2026 年 11 月月度申报'))
        d = H.deadlines('简化管理', TODAY)
        self.assertEqual(d[0], (dt.date(2027, 1, 15), '2026 年第 4 季度申报'))
        d = H.deadlines('登记管理', TODAY)
        self.assertTrue(all(x[0] == dt.date(2027, 3, 31) for x in d))


class TestUnits(unittest.TestCase):
    def test_units(self):
        self.assertAlmostEqual(H.to_tons('120', 'kg')[0], 0.12)
        self.assertEqual(H.to_tons('2', '吨')[0], 2)
        self.assertIsNone(H.to_tons('200', 'L')[0])
        self.assertIn('体积', H.to_tons('200', 'L')[1])
        self.assertIn('个数', H.to_tons('3', '桶')[1])


class TestDemo(unittest.TestCase):
    def setUp(self):
        self.rows, self.fs = run(DEMO, province='浙江', licensed=['ZJ-HW-0000'])

    def has(self, line, text, item=None):
        for f in self.fs:
            if f.line == line and text in f.what and (item is None or f.item == item):
                return True
        return False

    def test_findings(self):
        self.assertTrue(self.has(3, '已在库 396 天'))
        self.assertTrue(self.has(5, '离一年不到 30 天'))
        self.assertTrue(self.has(17, '没有转移联单编号', 7))
        self.assertTrue(self.has(17, '没填经营许可证编号', 5))
        self.assertTrue(self.has(9, '经办人', 3))
        self.assertTrue(self.has(11, '末两位对不上', 3))
        self.assertTrue(self.has(10, '第 2 天才入库'))
        self.assertTrue(self.has(13, '体积'))
        self.assertTrue(self.has(17, '比入库 4.200 t 还多'))
        self.assertTrue(self.has(18, '没有入库记录'))
        # 已出库的 RQ010、RQ020 不该报在库天数
        self.assertFalse(any('RQ010' in f.what and '在库' in f.what for f in self.fs))
        # 有证、有联单的 2024 委外不报
        self.assertFalse(any(f.line == 8 for f in self.fs))

    def test_local_storage_not_mapped_to_1175(self):
        for f in self.fs:
            if '在库' in f.what:
                self.assertEqual(f.item, 0)

    def test_no_province_no_limit(self):
        _, fs = run(DEMO)
        self.assertFalse(any(f.level == '高' and '在库' in f.what for f in fs))
        self.assertTrue(any(f.level == '提示' and '超过一年' in f.what for f in fs))

    def test_operator_one_year(self):
        _, fs = run(DEMO, unit_type='经营')
        hit = [f for f in fs if '已在库 396 天' in f.what]
        self.assertTrue(hit and hit[0].level == '高' and '第五百三十五条' in hit[0].fix)

    def test_yearly(self):
        yt, skipped = H.yearly_generation(self.rows)
        self.assertAlmostEqual(yt[2025], 4.5)
        self.assertEqual(skipped, 1)


class TestEdge(unittest.TestCase):
    def test_gbk_and_missing_cols(self):
        p = tempfile.NamedTemporaryFile(suffix='.csv', delete=False)
        p.write('环节,时间,危险废物名称,数量,计量单位\n产生,2026-12-01,废矿物油,0.1,t\n'.encode('gb18030'))
        p.close()
        _, fs = run(p.name)
        self.assertTrue(any('表里没有这些列' in f.what and '危险废物代码' in f.what for f in fs))

    def test_bad_stage_and_code(self):
        p = write_csv(HEAD + '处理,B1,2026-12-01,废矿物油,HW08,900-214-08,0.1,t,C1,桶,1,F1,张,贮存,,,,,\n'
                             '产生,B2,2026-12-11,废矿物油,HW08,9002140,0.1,t,C2,桶,1,F1,张,贮存,,,,,\n')
        _, fs = run(p)
        self.assertTrue(any('认不出' in f.what for f in fs))
        self.assertTrue(any('格式不对' in f.what for f in fs))

    def test_exempt_receiver(self):
        p = write_csv(HEAD + '委外,W1,2026-12-01,废铅蓄电池,HW31,900-052-31,0.1,t,C1,托盘,1,,,,R1,某豁免管理单位,,330100000001,R4\n')
        _, fs = run(p)
        self.assertFalse(any(f.item == 5 for f in fs))

    def test_cli(self):
        out = tempfile.mktemp(suffix='.md')
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'hw_ledger_check.py'), 'check', DEMO,
                            '--today', '2026-12-11', '--province', '浙江', '-o', out], capture_output=True)
        self.assertEqual(r.returncode, 1)
        txt = open(out, encoding='utf-8').read()
        self.assertIn('登记管理', txt)
        self.assertIn('2027-03-31', txt)
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'hw_ledger_check.py'), 'penalty'], capture_output=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn('第5项', r.stdout.decode('utf-8'))


if __name__ == '__main__':
    unittest.main()
