#!/usr/bin/env python3
"""Regression test for matched benchmark arm parsing; no PHP or DB required."""
import ast
import pathlib
import re
import unittest
import symtable

source=pathlib.Path(__file__).with_name("probe-framework-sql.py")
names={"arm_config","arm_workers","arm_pool_limit","arm_width"}
parsed=ast.parse(source.read_text())
module=ast.Module(body=[n for n in parsed.body if isinstance(n,ast.FunctionDef) and n.name in names],type_ignores=[])
flags=next(ast.literal_eval(n.value) for n in parsed.body if isinstance(n,ast.Assign) and any(
    isinstance(target,ast.Name) and target.id=="optimization_flags" for target in n.targets
))
scope={"re":re,"pool_limit":"64","optimization_flags":flags}
exec(compile(module,str(source),"exec"),scope)

class ArmConfigTest(unittest.TestCase):
    def test_comparison_suffixes_preserve_execution_mode(self):
        base="tensekai-worker-local4x32-historic-demand"
        for suffix,limit,workers in [("",64,4),("-reference",64,4),("-p32",32,4),("-p128",128,4),("-w8-p128",128,8),("-routecache",64,4),("-reference-p32",32,4)]:
            with self.subTest(suffix=suffix):
                arm=base+suffix
                self.assertEqual(scope["arm_config"](arm)[0],base)
                self.assertEqual(scope["arm_pool_limit"](arm),limit)
                self.assertEqual(scope["arm_workers"](arm),workers)
                self.assertEqual(scope["arm_width"](arm),32)
    def test_serial_reference(self):
        self.assertEqual(scope["arm_config"]("tensekai-worker-serial4-historic-reference"),("tensekai-worker-serial4-historic",{"reference"}))
        self.assertEqual(scope["arm_width"]("tensekai-worker-serial4-historic-reference"),1)
    def test_optimizations_keep_the_baseline_and_change_one_flag(self):
        base="tensekai-worker-local4x32-historic-demand"
        for flag in flags:
            arm=base+"-"+flag
            with self.subTest(flag=flag):
                self.assertEqual(scope["arm_config"](arm),(base,{flag}))
                self.assertEqual(scope["arm_pool_limit"](arm),64)
                self.assertEqual(scope["arm_width"](arm),32)
        with self.assertRaises(AssertionError):
            scope["arm_config"](base+"-handoff-arena")

    def test_docker_reference_name_is_module_global(self):
        table=symtable.symtable(source.read_text(),str(source),'exec')
        launch=next(child for child in table.get_children() if child.get_name()=='launch')
        self.assertTrue(launch.lookup('name').is_global(), 'Docker reference name must not be shadowed by an arm modifier')

    def test_conflicting_pool_sizes(self):
        with self.assertRaises(AssertionError):
            scope["arm_config"]("tensekai-worker-local4x32-historic-demand-p32-p128")

if __name__=="__main__": unittest.main()
