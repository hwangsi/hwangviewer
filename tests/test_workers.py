"""Tests for the worker processes of the program (dicom_viewer._get_pool).

    python -m unittest discover -s tests
"""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

try:
    import PyQt6                                    # noqa: F401
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

_line = None


def call(port):
    """In a worker: a connection that is there for as long as the process is."""
    global _line
    _line = socket.create_connection(('127.0.0.1', port))
    _line.recv(1)              # when all have called: until then none of them gets a second one of these


def throttling():
    """What this process has asked Windows about its speed: (what it decides itself, what of that is on),
    or () on Windows 10, which can be asked but does not tell."""
    import ctypes
    kernel = ctypes.WinDLL('kernel32')
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.GetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    state = (ctypes.c_uint32 * 3)(1, 0, 0)
    if not kernel.GetProcessInformation(kernel.GetCurrentProcess(), 4, state, ctypes.sizeof(state)):
        failed = ctypes.WinError()
        if failed.winerror == 87:           # the parameter is incorrect
            return ()
        raise failed
    return state[1], state[2]


def program(port):
    """Stands for the program: its workers, some at work and some not, and nothing else."""
    import dicom_viewer as dv
    pool, n = dv._get_pool(), dv._pool_worker_count()
    list(pool.map(call, [port] * n))
    pool.submit(time.sleep, 120)
    print('ready', flush=True)
    time.sleep(120)


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class Workers(unittest.TestCase):
    def test_what_they_work_with_does_without_qt(self):
        code = ("import sys, hv_dicom, hv_library, hv_collection, hv_anonymize, hv_export, hv_nifti; "
                "sys.exit(any(m.startswith('PyQt') for m in sys.modules))")
        self.assertEqual(subprocess.run([sys.executable, '-c', code], cwd=os.path.dirname(HERE)).returncode, 0)

    def test_numpy_sets_aside_memory_for_one_thread_only(self):
        """And not 32 MB for each core in every process: 5.9 GB on a PC with 20."""
        code = ("import os, sys\n"
                "class Look:\n"
                "    def find_spec(self, name, *_):\n"
                "        if name == 'numpy': print(os.environ.get('OPENBLAS_NUM_THREADS'), flush=True)\n"
                "sys.meta_path.insert(0, Look())\n"
                "import dicom_viewer as dv\n"
                "print(dv._get_pool().submit(os.getenv, 'OPENBLAS_NUM_THREADS').result(60), flush=True)\n"
                "dv._shutdown_pools()\n")
        tmp = tempfile.mkdtemp(prefix='hvwork-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if k != 'OPENBLAS_NUM_THREADS'}
        env.update(LOCALAPPDATA=tmp, APPDATA=tmp, QT_QPA_PLATFORM='offscreen')
        for given, wanted in ((None, '1'), ('3', '3')):         # (what the user has set stays)
            if given:
                env['OPENBLAS_NUM_THREADS'] = given
            done = subprocess.run([sys.executable, '-c', code], cwd=os.path.dirname(HERE), env=env,
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(done.stdout.split(), [wanted, wanted], done.stderr)     # here, and in a worker

    @unittest.skipUnless(sys.platform == 'win32', "a matter of Windows")
    def test_windows_does_not_slow_them_down_in_the_background(self):
        code = ("import test_workers as t, dicom_viewer as dv\n"
                "dv.full_speed()\n"
                "print(*t.throttling(), *dv._get_pool().submit(t.throttling).result(60), flush=True)\n"
                "dv._shutdown_pools()\n")
        tmp = tempfile.mkdtemp(prefix='hvwork-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        done = subprocess.run([sys.executable, '-c', code], cwd=HERE, capture_output=True, text=True, timeout=120,
                              env={**os.environ, 'LOCALAPPDATA': tmp, 'APPDATA': tmp, 'QT_QPA_PLATFORM': 'offscreen'})
        asked = [int(x) for x in done.stdout.split()]
        if not asked and not done.returncode:
            self.skipTest("this Windows does not tell")
        self.assertEqual(len(asked), 4, done.stderr)
        for own, on in (asked[:2], asked[2:]):              # here, and in a worker
            self.assertEqual((own & 1, on), (1, 0))         # the speed is ours to say, and it is not held down

    def test_they_end_when_the_program_is_ended_by_force(self):
        """Or they stay for good, and keep the EXE from being replaced."""
        tmp = tempfile.mkdtemp(prefix='hvwork-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        server = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(server.close)
        server.settimeout(60)
        code = f"import test_workers; test_workers.program({server.getsockname()[1]})"
        viewer = subprocess.Popen(
            [sys.executable, '-c', code], cwd=HERE, stdout=subprocess.PIPE, text=True,
            env={**os.environ, 'LOCALAPPDATA': tmp, 'APPDATA': tmp, 'QT_QPA_PLATFORM': 'offscreen'})
        self.addCleanup(viewer.stdout.close)
        self.addCleanup(viewer.wait)
        self.addCleanup(viewer.kill)
        lines = []
        for _ in range(max(2, min(os.cpu_count() or 4, 8))):
            lines.append(server.accept()[0])
            self.addCleanup(lines[-1].close)
        for line in lines:
            line.sendall(b'.')
        self.assertEqual(viewer.stdout.readline().strip(), 'ready')
        for line in lines:
            line.settimeout(0.05)
            self.assertRaises(TimeoutError, line.recv, 1)          # it is there
        viewer.kill()
        for line in lines:
            line.settimeout(15)
            try:
                self.assertEqual(line.recv(1), b'')
            except ConnectionResetError:
                pass


if __name__ == '__main__':
    unittest.main()
