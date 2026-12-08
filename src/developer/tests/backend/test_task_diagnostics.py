from backend.app.task_diagnostics import TaskDiagnostics


def test_typescript_and_pytest_locations(tmp_path):
    parser=TaskDiagnostics(tmp_path)
    for chunk in [b'src/App.tsx(3,8): error T', b'S2322: incompatible\n',
                  b'\x1b[31msrc/View.ts:9:2 - error TS2304: missing\x1b[0m\n',
                  b'_____ TestForm.test_save[a] _____\n',b'tests/test_form.py:17: AssertionError\n',
                  b'FAILED tests/test_form.py::TestForm::test_save[a] - assert False\n',
                  b'../outside.ts(1,1): error TS1000: bad\n']:
        parser.feed(chunk)
    first,second,_,failure,outside=parser.entries
    assert (first['path'],first['line'],first['column'],first['code'])==('src/App.tsx',3,8,'TS2322')
    assert (second['line'],second['column'],second['message'])==(9,2,'missing')
    assert (failure['test'],failure['line'],failure['column'])==('tests/test_form.py::TestForm::test_save[a]',17,None)
    assert outside['path'] is None
