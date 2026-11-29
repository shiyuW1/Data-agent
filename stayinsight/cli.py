"""StayInsight统一命令入口。"""

import argparse
import sys


def main(argv=None):
    arguments = list(
        sys.argv[1:] if argv is None else argv
    )

    # 这里只选择运行模式，其余参数交给对应模式解析。
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--query-only", action="store_true")

    mode, remaining = parser.parse_known_args(arguments)

    if mode.query_only:
        from stayinsight.commands.query import main as query_main

        return query_main(remaining)

    from stayinsight.commands.investigate import main as investigate_main

    return investigate_main(remaining)