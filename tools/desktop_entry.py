import sys
from cphotos_gps.workbench.server import main

if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--smoke-test':
        from cphotos_gps.workbench.smoke import run
        sys.exit(run(sys.argv[2]))
    main(['--desktop','--port','0',*sys.argv[1:]])
