import ast, copy, io, pathlib, sys, unittest
base = pathlib.Path(__file__).resolve().parent
app = base.parent.parent / "app"
sys.path.insert(0, str(app))
import weekly_schedule as target
source = ast.parse(pathlib.Path(target.__file__).read_text(encoding="utf-8"))
generated = ast.parse((base / 'mutmut_checkin_fixture.py').read_text(encoding="utf-8"))
original = next(n for n in source.body if isinstance(n, ast.FunctionDef) and n.name == 'in_check_in_window')
orig = next(n for n in generated.body if isinstance(n, ast.FunctionDef) and n.name == 'x_in_check_in_window__mutmut_orig')
orig.name = original.name
assert ast.dump(orig, include_attributes=False) == ast.dump(original, include_attributes=False)
mutants = [n for n in generated.body if isinstance(n, ast.FunctionDef) and n.name.startswith('x_in_check_in_window__mutmut_') and n.name.rsplit('_',1)[-1].isdigit()]
sys.path.insert(0, str(app / 'tests'))
import test_human_checkin, test_ai_checkin
for group, module in [('human',test_human_checkin),('ai',test_ai_checkin)]:
    print(group)
    killed = 0
    for mut in mutants:
        ns = dict(vars(target))
        exec(compile(ast.fix_missing_locations(ast.Module(body=[copy.deepcopy(mut)],type_ignores=[])), '<mutant>', 'exec'), ns)
        module.in_check_in_window = ns[mut.name]
        result = unittest.TextTestRunner(stream=io.StringIO()).run(unittest.defaultTestLoader.loadTestsFromModule(module))
        caught = not result.wasSuccessful()
        killed += caught
        print(mut.name, 'killed' if caught else 'survived', ast.unparse(mut.body[-1]))
    print(f'{killed}/{len(mutants)} = {killed/len(mutants):.2%}')
