"""Synthetic fixtures, loaded only by the explicitly selected demo runtime."""


def seed(store):
    if store.list_accounts() or store.list_tasks():
        return
    main = store.create_account('日常账号', 'demo_daily')
    study = store.create_account('学习专用', 'demo_study')
    spare = store.create_account('备用账号', 'demo_spare')
    store.update_account(spare['id'], spare['revision'], {'enabled': False})
    tasks = [
        dict(name='每日社区签到', kind='sign', account_id=main['id'], target='@demo_checkin_bot', enabled=True,
             schedule={'time': '08:30', 'timezone': 'Asia/Shanghai'}, steps=[{'type': 'send', 'text': '/checkin'}]),
        dict(name='学习小组打卡', kind='sign', account_id=study['id'], target='-1002000000001', enabled=True,
             schedule={'time': '09:00', 'timezone': 'Asia/Shanghai'}, steps=[{'type': 'send', 'text': '早上好，开始今天的学习。'}]),
        dict(name='云端服务签到', kind='sign', account_id=main['id'], target='@demo_cloud_bot', enabled=True,
             schedule={'time': '21:00', 'timezone': 'Asia/Shanghai'}, steps=[{'type': 'send', 'text': '/start'}, {'type': 'wait', 'seconds': 2}, {'type': 'click', 'text': '每日签到'}]),
        dict(name='社区活动监听', kind='monitor', account_id=main['id'], target='-1002000000002', enabled=True,
             steps=[{'type': 'click', 'text': '领取'}], match={'include': ['红包'], 'exclude': ['已结束'], 'buttons': ['领取'], 'sender': None}),
        dict(name='学习群自动回复', kind='reply', account_id=study['id'], target='-1002000000001', enabled=True, steps=[],
             match={'include': ['资料'], 'exclude': [], 'buttons': [], 'sender': None}, reply={'text': '资料已整理，请查看群置顶。', 'daily_limit': 5, 'retract_after': 60}),
        dict(name='周末活动提醒', kind='sign', account_id=main['id'], target='-1002000000003', enabled=False,
             schedule=None, steps=[{'type': 'send', 'text': '记得参加本周的交流活动。'}]),
    ]
    created = [store.create_task(task) for task in tasks]
    # These records are visibly labelled synthetic through the demo environment.
    for index, task in enumerate(created[:2]):
        run, _ = store.reserve_run(task['id'], task['revision'], f'demo-seed:{index}', 'schedule')
        store.set_run_status(run['id'], 'running')
        action = store.begin_action(run['id'], 0, 'send')
        store.finish_action(action['id'], 'submitted', '模拟接口已返回', message_id=store.next_demo_message_id())
        store.set_run_status(run['id'], 'submitted', '演示记录：动作已提交，等待可关联回执')
