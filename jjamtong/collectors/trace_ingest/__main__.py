import sys

if sys.argv[1:2] == ["first-request"]:
    from .first_request import main
    raise SystemExit(main(sys.argv[2:]))

from .ingest import main

main()
