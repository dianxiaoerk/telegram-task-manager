"""Real HTTP smoke test on an ephemeral loopback port, without Telegram I/O."""
import asyncio
import json
import os
import platform
from types import SimpleNamespace
from unittest.mock import patch

import aiohttp
import telethon
import cryptg
import test_security as fixture


async def main():
    app = fixture.app
    with patch.dict(os.environ, {"PORT": "0", "ABC1_WEB_HOST": "127.0.0.1", "ABC1_ALLOW_REGISTRATION": "false"}):
        runner = await app.start_web_server()
        try:
            host, port = runner.addresses[0][:2]
            assert host == "127.0.0.1"
            base = f"http://127.0.0.1:{port}"
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                response = await session.get(base + "/")
                assert response.status == 200 and "Telegram" in await response.text()
                response = await session.get(base + "/api/auth/me")
                assert response.status == 401
                response = await session.post(base + "/api/auth/register", json={"username": "stranger", "password": "test-password"})
                assert response.status == 403
                response = await session.post(base + "/api/auth/login", json={"username": "admin", "password": "wrong-password"})
                assert response.status == 401
                response = await session.post(base + "/api/auth/login", json={"username": "admin", "password": "offline-test-only-password"})
                assert response.status == 200
                token = (await response.json())["data"]["token"]
                headers = {"Authorization": "Bearer " + token}
                response = await session.get(base + "/api/auth/me", headers=headers)
                assert response.status == 200 and (await response.json())["user"]["role"] == "admin"
                response = await session.post(base + "/api/history/clean", headers=headers, json={"days": 1})
                assert response.status == 400
                response = await session.post(base + "/api/system/manual-submit", headers=headers, json={"enabled": True})
                assert response.status == 400
                # The Bot draft editor and real HTTP routes share exactly one JSON task.
                app.DataManager.write_json(app.ACCOUNTS_FILE,[{'id':'a1','owner':'admin','name':'fixture','is_active':True}])
                app.MultiAccountManager.active_clients={'a1':SimpleNamespace(is_connected=lambda:True)}
                task={'type':'sign','name':'HTTP编辑校验','account_id':'a1','target':'@fixture_bot',
                      'cron_time':'08:30','enabled':True,'actions':[{'type':'send_command','content':'old'}]}
                response=await session.post(base+'/api/tasks/save_single',headers=headers,json={'task':task})
                assert response.status==200
                task=(await response.json())['task']
                from test_bot_tasks import Event,reply_action
                panel=app.get_bot_task_panel()
                callback=Event(f'tp:input:{panel.ref(task)}:{panel.revision(task)}:content:0'.encode())
                callback.sender_id=callback.chat_id=app.SUPER_ADMIN_ID
                await app.handle_control_panel_callback(callback)
                message=Event();message.sender_id=message.chat_id=app.SUPER_ADMIN_ID;message.raw_text='/start'
                await app.handle_bot_private_message(message)
                response=await session.get(base+'/api/tasks',headers=headers)
                assert (await response.json())['tasks'][0]['actions'][0]['content']=='old'
                confirm=Event(reply_action(message,'确认保存'));confirm.message_id=message.last_reply_id
                confirm.sender_id=confirm.chat_id=app.SUPER_ADMIN_ID
                await app.handle_control_panel_callback(confirm)
                response=await session.get(base+'/api/tasks',headers=headers)
                saved=(await response.json())['tasks'][0]
                assert saved['actions'][0]['content']=='/start' and saved['cron_time']=='08:30'
                assert not app.MultiAccountManager.background_tasks, 'Saving content must not spawn execution'
                dashboard = await (await session.get(base+'/api/tasks', headers=headers)).json()
                info = dashboard['overview']['items'][saved['id']]
                assert info['online'] and not info['history'] and dashboard['overview']['sign_notice'] == '未配置'
                preview = await session.post(base+'/api/tasks/test', headers=headers, json={'taskId':saved['id']})
                assert preview.status == 200 and (await preview.json())['preview_only'] and not panel.history.rows
                run_url = base+'/api/tasks/run'
                run_request = {'taskId':saved['id'], 'revision':info['revision']}
                assert (await session.post(run_url, json=run_request)).status == 401
                assert (await session.post(run_url, headers=headers, json=run_request)).status == 400
                assert (await session.post(run_url, headers=headers, json=dict(run_request,confirm=True,revision='old'))).status == 409
                assert not panel.history.rows
                grab={'type':'grab','name':'HTTP红包校验','account_id':'a1','target_chat':'@fixture_group',
                      'target_bot':'@fixture_bot','enabled':True,'button_keywords':['领取'],
                      'workflow':{'mode':'once','candidate_button_words':['红包'],'quiz_enabled':False}}
                response=await session.post(base+'/api/tasks/save_single',headers=headers,json={'task':grab})
                assert response.status==200;grab=(await response.json())['task']
                callback=Event(f'tp:gf:{panel.ref(grab)}:{panel.revision(grab)}:kw'.encode())
                callback.sender_id=callback.chat_id=app.SUPER_ADMIN_ID
                await app.handle_control_panel_callback(callback)
                message=Event();message.sender_id=message.chat_id=app.SUPER_ADMIN_ID;message.raw_text='领取红包,開'
                await app.handle_bot_private_message(message)
                response=await session.get(base+'/api/tasks',headers=headers)
                before=next(t for t in (await response.json())['tasks'] if t['id']==grab['id'])
                assert before['button_keywords']==['领取']
                confirm=Event(reply_action(message,'确认保存'));confirm.message_id=message.last_reply_id
                confirm.sender_id=confirm.chat_id=app.SUPER_ADMIN_ID
                await app.handle_control_panel_callback(confirm)
                response=await session.get(base+'/api/tasks',headers=headers)
                after=next(t for t in (await response.json())['tasks'] if t['id']==grab['id'])
                assert after['button_keywords']==['领取红包','開']
                assert after['workflow']==grab['workflow'], 'Default keyword edit cannot rewrite candidates'
                assert not app.MultiAccountManager.background_tasks
                # A fractional first-claim delay is draft-only until confirmed and is visible on Web.
                before_delay=after
                callback=Event(f'tp:gf:{panel.ref(after)}:{panel.revision(after)}:cwait'.encode())
                callback.sender_id=callback.chat_id=app.SUPER_ADMIN_ID
                await app.handle_control_panel_callback(callback)
                message=Event();message.sender_id=message.chat_id=app.SUPER_ADMIN_ID;message.raw_text='3.5'
                await app.handle_bot_private_message(message)
                response=await session.get(base+'/api/tasks',headers=headers)
                assert next(t for t in (await response.json())['tasks'] if t['id']==after['id'])==before_delay
                confirm=Event(reply_action(message,'确认保存'));confirm.message_id=message.last_reply_id
                confirm.sender_id=confirm.chat_id=app.SUPER_ADMIN_ID
                await app.handle_control_panel_callback(confirm)
                response=await session.get(base+'/api/tasks',headers=headers)
                after=next(t for t in (await response.json())['tasks'] if t['id']==after['id'])
                assert after=={**before_delay,'workflow':{**before_delay['workflow'],'claim_delay':3.5}}
                assert not app.MultiAccountManager.background_tasks
                # New quiz menu edits use the same task and never invoke the AI/Telegram engine.
                assert '未配置 AI 密钥' in panel.quiz_status_text()
                callback=Event(f'tp:gc:{panel.ref(after)}:{panel.revision(after)}:quiz:on'.encode())
                callback.sender_id=callback.chat_id=app.SUPER_ADMIN_ID
                await app.handle_control_panel_callback(callback)
                response=await session.get(base+'/api/tasks',headers=headers)
                before_quiz=next(t for t in (await response.json())['tasks'] if t['id']==after['id'])
                assert before_quiz==after
                confirm=Event(next(getattr(b,'button',b).data for _,kw in callback.edits[-1:] for row in kw['buttons'] for b in row if '确认保存' in getattr(b,'button',b).text))
                confirm.sender_id=confirm.chat_id=app.SUPER_ADMIN_ID;confirm.message_id=callback.message_id
                await app.handle_control_panel_callback(confirm)
                response=await session.get(base+'/api/tasks',headers=headers)
                quiz_saved=next(t for t in (await response.json())['tasks'] if t['id']==after['id'])
                expected={**after,'workflow':{**after['workflow'],'quiz_enabled':True}}
                assert quiz_saved==expected and not app.MultiAccountManager.background_tasks
                callback=Event(f'tp:gc:{panel.ref(quiz_saved)}:{panel.revision(quiz_saved)}:qfmt:choice'.encode())
                callback.sender_id=callback.chat_id=app.SUPER_ADMIN_ID
                await app.handle_control_panel_callback(callback)
                confirm=Event(next(getattr(b,'button',b).data for _,kw in callback.edits[-1:] for row in kw['buttons'] for b in row if '确认保存' in getattr(b,'button',b).text))
                confirm.sender_id=confirm.chat_id=app.SUPER_ADMIN_ID;confirm.message_id=callback.message_id
                await app.handle_control_panel_callback(confirm)
                response=await session.get(base+'/api/tasks',headers=headers)
                quiz_saved=next(t for t in (await response.json())['tasks'] if t['id']==after['id'])
                assert quiz_saved=={**expected,'workflow':{**expected['workflow'],'quiz_format':'choice'}}
                assert not app.MultiAccountManager.background_tasks
                # Configure optional success-only speech using real Bot draft/confirm routes.
                post_task=quiz_saved
                callback=Event(f'tp:gf:{panel.ref(post_task)}:{panel.revision(post_task)}:pmsg'.encode())
                callback.sender_id=callback.chat_id=app.SUPER_ADMIN_ID
                await app.handle_control_panel_callback(callback)
                message=Event();message.sender_id=message.chat_id=app.SUPER_ADMIN_ID;message.raw_text='谢谢老板\n好运'
                await app.handle_bot_private_message(message)
                response=await session.get(base+'/api/tasks',headers=headers)
                assert next(t for t in (await response.json())['tasks'] if t['id']==post_task['id'])==post_task
                confirm=Event(reply_action(message,'确认保存'));confirm.message_id=message.last_reply_id
                confirm.sender_id=confirm.chat_id=app.SUPER_ADMIN_ID;await app.handle_control_panel_callback(confirm)
                response=await session.get(base+'/api/tasks',headers=headers)
                with_pool=next(t for t in (await response.json())['tasks'] if t['id']==post_task['id'])
                assert with_pool=={**post_task,'workflow':{**post_task['workflow'],'post_speak_messages':['谢谢老板','好运']}}
                callback=Event(f'tp:gc:{panel.ref(with_pool)}:{panel.revision(with_pool)}:post:on'.encode())
                callback.sender_id=callback.chat_id=app.SUPER_ADMIN_ID;await app.handle_control_panel_callback(callback)
                confirm=Event(next(getattr(b,'button',b).data for _,kw in callback.edits[-1:] for row in kw['buttons'] for b in row if '确认保存' in getattr(b,'button',b).text))
                confirm.sender_id=confirm.chat_id=app.SUPER_ADMIN_ID;confirm.message_id=callback.message_id
                await app.handle_control_panel_callback(confirm)
                response=await session.get(base+'/api/tasks',headers=headers)
                saved_post=next(t for t in (await response.json())['tasks'] if t['id']==post_task['id'])
                assert saved_post=={**with_pool,'workflow':{**with_pool['workflow'],'post_speak_enabled':True}}
                invalid={**saved_post,'workflow':{**saved_post['workflow'],'post_speak_messages':[]}}
                response=await session.post(base+'/api/tasks/save_single',headers=headers,json={'task':invalid})
                assert response.status==400 and (await response.json())['workflow_field']=='post_speak_messages'
                assert not app.MultiAccountManager.background_tasks
                # Participation is persisted separately from pending/won/lost results.
                assert (await session.get(base+'/api/tasks/participations')).status==401
                participations=app.get_participation_history()
                for i in range(12):
                    participations.record(saved_post,account_name='fixture',chat_id=-100123,message_id=i+1,chat_title='真实群名',chat_username='',receipt='',source='attempt',outcome='pending')
                response=await session.get(base+'/api/tasks/participations',headers=headers)
                ledger=(await response.json());assert len(ledger['records'])==10 and ledger['counts']['pending']==12
                record=ledger['records'][0]
                response=await session.post(base+'/api/tasks/participations/result',headers=headers,json={'id':record['id'],'revision':record['revision'],'outcome':'won'})
                assert response.status==200
                response=await session.post(base+'/api/tasks/participations/result',headers=headers,json={'id':record['id'],'revision':record['revision'],'outcome':'lost'})
                assert response.status==400, 'Stale result cannot overwrite a newer manual result'
                response=await session.get(base+'/api/tasks/participations',headers=headers)
                assert (await response.json())['counts']['won']==1
                for state, expected in [('pending',11), ('won',1), ('lost',0)]:
                    response = await session.get(base+'/api/tasks/participations?outcome='+state, headers=headers)
                    page = await response.json()
                    assert response.status == 200 and page['pagination']['total'] == expected
                    assert page['counts']['retained'] == 12 and all(row['outcome']==state for row in page['records'])
                assert (await session.get(base+'/api/tasks/participations?outcome=other', headers=headers)).status == 400
                assert not app.MultiAccountManager.background_tasks
                # Create both task types through the actual Bot controller, then read via HTTP.
                from test_bot_tasks import action,buttons
                from telethon.tl.types import User,Channel
                async def resolve(peer):
                    if peer=='@creator_bot':return User(id=7654321,first_name='创建测试机器人',bot=True,username='creator_bot')
                    return Channel(id=7654321,title='创建测试群',photo=None,date=None,megagroup=True,username='creator_group')
                app.MultiAccountManager.active_clients['a1'].get_entity=resolve
                async def cb(event,label):
                    out=Event(action(event,label));out.message_id=event.message_id
                    out.sender_id=out.chat_id=app.SUPER_ADMIN_ID
                    await app.handle_control_panel_callback(out);return out
                async def msg(text):
                    e=Event();e.sender_id=e.chat_id=app.SUPER_ADMIN_ID;e.raw_text=text
                    await app.handle_bot_private_message(e)
                    out=Event();out.sender_id=out.chat_id=app.SUPER_ADMIN_ID
                    out.edits=e.responses[-1:];out.message_id=e.last_reply_id
                    return out
                main_buttons=[getattr(b,'button',b) for row in app.get_settings_markup() for b in row]
                assert any(b.data==b'tp:new:sign' for b in main_buttons)
                assert any(b.data==b'tp:new:grab' for b in main_buttons)
                original=app.DataManager.read_json(app.CUSTOM_TASKS_FILE,[])
                for kind in ('sign','grab'):
                    e=Event(f'tp:new:{kind}'.encode());e.sender_id=e.chat_id=app.SUPER_ADMIN_ID
                    await app.handle_control_panel_callback(e);e=await cb(e,'fixture')
                    e=await msg('@creator_bot' if kind=='sign' else '@creator_group')
                    if kind=='sign':
                        e=await cb(e,'发送指令');e=await msg('/checkin');e=await msg('07:45')
                    else:
                        e=await msg('@creator_bot');e=await msg('领取红包')
                    e=await cb(e,'使用默认名称')
                    response=await session.get(base+'/api/tasks',headers=headers)
                    drafts=(await response.json())['tasks']
                    assert len(drafts)==len(original)+(kind=='grab'), 'Draft cannot persist a new task'
                    e=await cb(e,'创建为停用')
                    response=await session.get(base+'/api/tasks',headers=headers)
                    created=(await response.json())['tasks'][-1]
                    assert created['type']==kind and created['enabled'] is False
                    if kind=='sign':
                        assert created['target']=='7654321' and created['cron_time']=='07:45'
                        assert created['actions']==[{'type':'send_command','content':'/checkin'}]
                    else:
                        assert created['target_chat']=='-1000007654321' and created['target_bot']=='@creator_bot'
                        assert created['button_keywords']==['领取红包'] and created['enable_pre_speak'] is False
                    assert not app.MultiAccountManager.background_tasks
                response=await session.get(base+'/api/tasks',headers=headers)
                final=(await response.json())['tasks']
                assert len(final)==len(original)+2 and final[:len(original)]==original
                with patch.dict(os.environ, {"ABC1_ALLOW_REGISTRATION": "true"}):
                    response = await session.post(base + "/api/auth/register", json={"username": "ordinary", "password": "test-password"})
                    assert response.status == 200
                response = await session.post(base + "/api/auth/login", json={"username": "ordinary", "password": "test-password"})
                user_token = (await response.json())["data"]["token"]
                ordinary_headers={'Authorization':'Bearer '+user_token}
                other = await (await session.get(base+'/api/tasks', headers=ordinary_headers)).json()
                assert other['overview']['items'] == {} and other['overview']['pending_count'] == 0
                assert 'sign_notice' not in other['overview']
                denied = await session.post(run_url, headers=ordinary_headers, json=dict(run_request,confirm=True))
                assert denied.status == 403 and not panel.history.rows
                response=await session.get(base+'/api/tasks/participations',headers=ordinary_headers)
                assert response.status==200 and (await response.json())['pagination']['total']==0
                response=await session.get(base+'/api/tasks/participations?task_id='+saved_post['id'],headers=ordinary_headers)
                assert response.status==403
                response=await session.post(base+'/api/tasks/participations/result',headers=ordinary_headers,json={'id':record['id'],'revision':record['revision']+1,'outcome':'lost'})
                assert response.status==400
                own_account={'id':'ordinary-a','owner':'ordinary','name':'own','is_active':True}
                accounts=app.DataManager.read_json(app.ACCOUNTS_FILE,[]);app.DataManager.write_json(app.ACCOUNTS_FILE,accounts+[own_account])
                own_task={'id':'ordinary-g','type':'grab','account_id':'ordinary-a','owner':'ordinary','name':'own','target_chat':'@own_group','enabled':False}
                tasks=app.DataManager.read_json(app.CUSTOM_TASKS_FILE,[]);app.DataManager.write_json(app.CUSTOM_TASKS_FILE,tasks+[own_task])
                participations.record(own_task,account_name='own',chat_id=-100456,message_id=1,chat_title='自己的群',chat_username='',receipt='',source='attempt',outcome='pending')
                response=await session.get(base+'/api/tasks/participations',headers=ordinary_headers)
                own_data=await response.json();assert own_data['pagination']['total']==1
                own_record=own_data['records'][0]
                response=await session.post(base+'/api/tasks/participations/result',headers=ordinary_headers,json={'id':own_record['id'],'revision':own_record['revision'],'outcome':'lost'})
                assert response.status==200
                response = await session.get(base + "/api/system/forum-topics?chat_ref=@private_forum",
                                             headers={"Authorization": "Bearer " + user_token})
                assert response.status == 403
                print('Dashboard, legacy preview, explicit run validation, participation filters and viewer scope PASS')
            encrypted = cryptg.encrypt_ige(b"\0" * 32, b"\1" * 32, b"\2" * 32)
            assert cryptg.decrypt_ige(encrypted, b"\1" * 32, b"\2" * 32) == b"\0" * 32
            print(json.dumps({"http_smoke": "PASS", "participation_list_and_result_backfill":"PASS", "participation_permission_isolation":"PASS", "post_speak_draft_and_web_consistency":"PASS", "post_speak_save_did_not_send":"PASS", "claim_delay_to_web_consistency":"PASS", "quiz_settings_to_web_consistency":"PASS", "quiz_save_did_not_invoke_ai_or_telegram":"PASS", "bot_creation_to_web_consistency":"PASS", "both_task_types_created_without_execution":"PASS", "bot_draft_to_web_consistency":"PASS", "grab_rules_to_web_consistency":"PASS", "candidate_words_not_silently_changed":"PASS", "draft_save_does_not_execute":"PASS", "python": platform.python_version(),
                              "architecture": platform.machine(), "aiohttp": aiohttp.__version__,
                              "telethon": telethon.__version__, "cryptg_roundtrip": "PASS"}))
        finally:
            await runner.cleanup()
            fixture.tearDownModule()


if __name__ == "__main__":
    asyncio.run(main())
