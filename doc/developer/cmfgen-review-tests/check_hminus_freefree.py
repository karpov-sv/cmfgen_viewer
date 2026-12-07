#!/usr/bin/env python3
"""Compile real opacity/variation routines and verify H-minus derivatives.

The fixture zeroes only the additive bound-free cross-sections. All free-free
loading, table interpolation, depth selection and importance routing are native.
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import numpy as np

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True, help='Candidate source checkout or overlay')
    parser.add_argument('--base', type=Path, required=True, help='Built CMFGEN installation')
    parser.add_argument('--atomic', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--compiler', default='gfortran', help='gfortran executable or path')
    parser.add_argument('--link-flags', default='-L/opt/local/lib -lopenblas',
                        help='Platform BLAS/LAPACK linker flags (default is the local macOS installation)')
    args = parser.parse_args()
    root, base = args.root.resolve(), args.base.resolve()
    atomic = args.atomic.resolve()
    compiler = shutil.which(args.compiler)
    if compiler is None:
        raise SystemExit('Compiler not found: '+args.compiler)
    link_flags = shlex.split(args.link_flags)
    args.output.mkdir(parents=True, exist_ok=True)
    reports = []
    for optimization in ['-O0', '-O2']:
        with tempfile.TemporaryDirectory(prefix='hminus-native-') as name:
            work = Path(name)
            shutil.copyfile(atomic/'HYD/MI/13apr15/hmi_ff', work/'H0_FF')
            def run(command):
                result = subprocess.run(command, cwd=work, text=True, capture_output=True,
                                        env={**os.environ, 'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1'})
                if result.returncode:
                    raise RuntimeError(result.stdout + result.stderr)
                return result.stdout + result.stderr
            flags = [compiler, optimization, '-ffixed-line-length-none', '-fallow-argument-mismatch',
                     '-fcheck=all', '-ffpe-trap=invalid,zero,overflow', '-fopenmp',
                     '-I'+str(work), '-I'+str(base/'mod'), '-J'+str(work)]
            sources = ['newsubs/do_h0_ff.f', 'new_main/subs/var_op_v10.f']
            objects = []
            for source in sources:
                output = work/(Path(source).stem+'.o')
                run(flags+['-c', str(root/source), '-o', str(output)])
                objects.append(str(output))
            for source in ['newsubs/genopaeta_v10.f', 'lte_hydro/genopaeta_v10.f']:
                output = work/'genopaeta.o'
                run(flags+['-c', str(root/source), '-o', str(output)])
                executable = work/'test'
                run(flags+[str(HERE/'fixtures/hminus_freefree.f90'), *objects, str(output),
                           '-L'+str(base/'lib'), '-lsubs', '-lmod', *link_flags,
                           '-o', str(executable)])
                log = run([str(executable)])
                reports.append({'optimization': optimization, 'opacity_source': source, 'result': log.strip().splitlines()[-1]})
            # Replay the original continuous-opacity and cooling calls using real data.
            outputs = []
            for label, source in [('baseline', base/'newsubs/do_h0_ff.f'), ('candidate', root/'newsubs/do_h0_ff.f')]:
                run(flags+['-c', str(source), '-o', str(work/'replay.o')])
                run(flags+[str(HERE/'fixtures/hminus_freefree_replay.f90'), str(work/'replay.o'),
                           '-L'+str(base/'lib'), '-lsubs', '-lmod', *link_flags,
                           '-o', str(work/'replay')])
                log = run([str(work/'replay')])
                rows = [line.split() for line in log.splitlines() if len(line.split()) == 9]
                outputs.append(np.asarray(rows, dtype=float))
            assert outputs[0].shape == (100, 9)
            np.testing.assert_allclose(outputs[1], outputs[0], rtol=2e-14, atol=0)
            reports.append({'optimization': optimization, 'opacity_cooling_replay': '900 values matched within 2e-14'})
    (args.output/'results.json').write_text(json.dumps(reports, indent=2)+'\n')
    print(json.dumps(reports, indent=2))


if __name__ == '__main__':
    main()
