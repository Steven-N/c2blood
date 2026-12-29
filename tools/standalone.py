"""Port the eligible snapshot programs as independent entry points in one build."""
from pathlib import Path
import tempfile
from common import BUILD, ROOT, Problem, run
from inputs import Recipe, require
from build import Builder, output_for
from harness import Driver, compare


def check(builder=None):
    recipe = Recipe("standalone")
    (builder or Builder()).translate(recipe, out="standalone")
    p = output_for(recipe, "standalone")
    names, arms, references = [], [], []
    for unit, path, flags, _ in recipe.units:
        name = Path(path).stem
        names.append(name)
        generated = (p / "generated" / f"code_{unit}.blood").read_text()
        line = next(line for line in generated.splitlines() if f".{unit}_main(" in line)
        suffix = "?" if " fails " in line else ""
        arms.append(f'            "{name}" => vm.{unit}_main(){suffix}')
        exe = BUILD / "reference"
        run(["clang", "-std=gnu11", "-O1", "-ffp-contract=off", "-Werror=unsequenced",
             "-fsanitize=undefined,float-cast-overflow", "-fno-sanitize-recover=all",
             *flags, recipe.path / "src" / path, "-o", exe])
        references.append(run([exe], timeout=10))
    (p / "exercise.blood").write_text("""namespace standalone
pub fn execute(program: str) -> Vec<u8> fails { standalone.mem.Thrown } {
    provide { standalone.code.call.All } {
        let vm = machine()
        let status = match program {
""" + "\n".join(arms) + """
            _ => -1
        }
        if vm.fault || status != 0 || vm.sp != standalone.mem.STACK_LO {
            fail standalone.mem.Thrown {}
        }
        vm.captured()
    }
}
""")
    results = Driver("standalone", p)((0, 0, k.encode()) for k in names)
    for k, native, blood in zip(names, references, results):
        compare("fixture", k, (recipe.path / "src" / (k+".c")).read_bytes(), native, blood)
    return dict(passed=len(names), cases=names, failed=0, skipped={
        "except": "requires application-specific exception macros and support code"})


if __name__ == "__main__":
    print(check())
