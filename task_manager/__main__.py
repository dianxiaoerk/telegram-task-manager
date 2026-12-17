"""python -m task_manager --demo"""
import argparse
import logging


def main():
    parser = argparse.ArgumentParser(description='Telegram Task Manager 新版工作台')
    parser.add_argument('--demo', action='store_true', help='使用隔离的虚拟账号，不接入 Telegram')
    parser.add_argument('--data-dir', help='独立状态目录，禁止与其他实例共享')
    parser.add_argument('--host', help='监听地址，默认 127.0.0.1')
    parser.add_argument('--port', type=int, help='监听端口，默认 20225')
    args = parser.parse_args()
    from .config import Settings
    try:
        settings = Settings.from_env(demo=args.demo, data_dir=args.data_dir, host=args.host, port=args.port)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    from aiohttp import web
    from .api import create_app
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')
    web.run_app(create_app(settings), host=settings.host, port=settings.port, access_log=None)


if __name__ == '__main__':
    main()
