import json

from .pilot import rehearsal


if __name__ == '__main__':
    with rehearsal() as job:
        print(json.dumps([job.run(), job.run()], indent=2))
