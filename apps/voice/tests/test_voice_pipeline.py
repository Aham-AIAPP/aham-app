import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

_root=tempfile.TemporaryDirectory()
os.environ['RECORDING_AI_HOME']=_root.name
from backend.app import main as m, voice_integration as v, voice_worker as worker
from fastapi import HTTPException
from fastapi.testclient import TestClient


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();m.BASE=Path(self.tmp.name);m.APP_DATA=m.BASE/'app-data';m.APP_DATA.mkdir()
        m.DB_PATH=m.APP_DATA/'test.sqlite';m.RECORDINGS=m.APP_DATA/'recordings';m.RECORDINGS.mkdir()
        m.ensure_schema();v.ensure_schema()
        (m.BASE/'private').mkdir()
        (m.BASE/'private/voice-integration.json').write_text(json.dumps({'dws_profile':'profile','owner_id':'alice','pilot_uuid':'pilot','public_issuer':'https://example.com/voice'}))
        (m.BASE/'private/mcp-bridge-key').write_bytes(b'k'*32)
        with m.db() as c:
            for uid in ('alice','bob'):
                c.execute("insert into users(id,username,name,email,dept,role,last_active_at,must_change_password) values(?,?,?,?,?,'member',?,0)",(uid,uid,uid,uid+'@example.com','Test',m.now()))
        self.user=v.owner('alice');self.sid,_=v.add_source({'taskUuid':'pilot','title':'Original','startTime':1700000000000})
        audio=m.BASE/'input.ogg';audio.write_bytes(b'audio')
        v.source_update(self.sid,audio_path=str(audio),audio_sha256=v.sha256(audio))
        with patch.object(m,'probe_duration',return_value=60):self.rid=v.import_source(v.get_source(self.sid),self.user)
        with m.db() as c:
            self.jid=c.execute('select id from voice_jobs').fetchone()[0]
            c.execute('update voice_jobs set recording_id=? where id=?',(self.rid,self.jid))

    def tearDown(self):self.tmp.cleanup()

    def test_idempotent_import_and_scan(self):
        self.assertFalse(v.add_source({'taskUuid':'pilot','title':'New'})[1])
        self.assertEqual(self.rid,v.import_source(v.get_source(self.sid),self.user))
        self.assertEqual(self.jid,v.enqueue(self.rid,'alice'))
        with m.db() as c:self.assertEqual(c.execute('select count(*) from recordings').fetchone()[0],1)

    def test_title_conflict_preserves_manual_title(self):
        v.source_update(self.sid,generated_title='Generated')
        with m.db() as c:c.execute('update recordings set title=? where id=?',('Manual',self.rid))
        with self.assertRaises(v.TitleConflict):v.apply_title(v.get_source(self.sid),self.user)
        with patch.object(v,'dws') as cmd:
            with self.assertRaises(v.TitleConflict):v.writeback(v.get_source(self.sid),self.user)
            cmd.assert_not_called()

    def test_unknown_write_result_readback_avoids_duplicate(self):
        v.source_update(self.sid,generated_title='Generated')
        with m.db() as c:c.execute('update recordings set title=? where id=?',('Generated',self.rid))
        with patch.object(v,'basic',return_value={'title':'Generated'}),patch.object(v,'dws') as cmd:
            v.writeback(v.get_source(self.sid),self.user);cmd.assert_not_called()
        self.assertEqual(v.get_source(self.sid)['remote_applied_title'],'Generated')

    def test_dingtalk_date_prefix_is_verified_after_cli_error(self):
        v.source_update(self.sid,generated_title='2023-11-15｜测试会议主题')
        with m.db() as c:c.execute('update recordings set title=? where id=?',('2023-11-15｜测试会议主题',self.rid))
        source=v.get_source(self.sid);theme,expected=v.remote_title_values(source)
        actual=next(t for t in expected if t!=theme)
        with patch.object(v,'basic',side_effect=[{'title':'Original'},{'title':actual}]),patch.object(v,'dws',side_effect=RuntimeError('verification failed')):
            v.writeback(source,self.user)
        self.assertEqual(v.get_source(self.sid)['remote_applied_title'],actual)

    def test_resume_summary_does_not_repeat_asr(self):
        with m.db() as c:
            c.execute("update recordings set asr_status='done',summary_status='done' where id=?",(self.rid,))
            c.execute("update voice_jobs set stage='summary',status='running'")
        v.set_state('auto_title',False)
        worker.recover();job=worker.claim()
        with patch.object(m,'transcribe_recording') as asr,patch.object(m,'summarize_recording') as summary:
            v.run_job(job);asr.assert_not_called();summary.assert_not_called()
        self.assertIsNone(v.state('pilot_passed'))

    def test_acl_signature_and_scope(self):
        self.assertEqual(v.read_action('recordings',{},v.owner('bob'))['items'],[])
        with self.assertRaises(HTTPException):v.read_action('detail',{'recording_id':self.rid},v.owner('bob'))
        client=TestClient(m.app)
        def request(action,user='alice',scopes=['voice:read'],stamp=None):
            body=json.dumps({'action':action,'user_id':user,'arguments':{},'scopes':scopes}).encode();stamp=stamp or str(time.time())
            sig=hmac.new(b'k'*32,stamp.encode()+b'\n'+body,hashlib.sha256).hexdigest()
            return client.post('/api/internal/voice-mcp',content=body,headers={'X-Voice-Time':stamp,'X-Voice-Signature':sig})
        self.assertEqual(request('recordings').status_code,200)
        self.assertEqual(request('sync').status_code,403)
        self.assertEqual(request('sync','bob',['voice:read','voice:manage']).status_code,403)
        self.assertEqual(request('recordings',stamp='1').status_code,401)
        self.assertEqual(client.post('/api/internal/voice-mcp',json={}).status_code,401)

    def test_hotwords_atomic_upsert_isolation_and_asr_package(self):
        m.create_hotword({'word':'保留词','aliases':'原别名'},self.user)
        m.create_hotword({'word':'金蝶','aliases':'其他用户别名'},v.owner('bob'))
        with m.db() as c:external=[dict(r) for r in c.execute("select * from hotwords where source!='manual' or owner_id is null or owner_id!='alice'")]
        result=v.update_hotwords({'entries':[{'word':'金蝶','aliases':['金碟'],'weight':9},{'word':'Orchisky'}]},self.user)
        self.assertEqual(result['created'],2)
        result=v.update_hotwords({'entries':[{'word':'金蝶','weight':10},{'word':'orchisky'}]},self.user)
        self.assertEqual((result['updated'],result['unchanged']),(1,1))
        items=v.read_action('hotwords',{'query':'金碟'},self.user)['items']
        self.assertEqual(len(items),1);self.assertEqual(items[0]['weight'],10)
        self.assertEqual(v.read_action('hotwords',{'query':'金碟'},v.owner('bob'))['items'],[])
        self.assertEqual(len(v.read_action('hotwords',{'limit':2},self.user)['items']),2)
        self.assertTrue(v.read_action('hotwords',{'limit':2},self.user)['has_more'])
        with m.db() as c:
            self.assertEqual(external,[dict(r) for r in c.execute("select * from hotwords where source!='manual' or owner_id is null or owner_id!='alice'")])
            rec=dict(c.execute('select * from recordings where id=?',(self.rid,)).fetchone())
            package=m.build_hotword_package(c,rec,self.user,persist=False)
            self.assertIn('金碟',json.dumps(package,ensure_ascii=False))
        v.update_hotwords({'entries':[{'word':'金蝶','active':False,'kind':'产品'}]},self.user)
        with m.db() as c:
            package=m.build_hotword_package(c,rec,self.user,persist=False)
            self.assertNotIn('金碟',json.dumps(package,ensure_ascii=False))
        m.ensure_schema()
        self.assertEqual(v.read_action('hotwords',{'query':'金蝶'},self.user)['items'][0]['active'],0)
        for invalid in [{'word':'合法词'},{'word':'非法 词'}], [{'word':'词','weight':True}], [{'word':'词','owner_id':'bob'}], [{'word':'重复'},{'word':'重复'}]:
            with self.assertRaises(HTTPException):v.update_hotwords({'entries':invalid},self.user)
        self.assertEqual(v.read_action('hotwords',{'query':'合法词'},self.user)['items'],[])
        self.assertEqual(v.read_action('hotwords',{'query':'保留词'},self.user)['items'][0]['aliases'],'原别名')

    def test_hotword_bridge_scope_required(self):
        client=TestClient(m.app)
        def request(scopes,user='alice'):
            body=json.dumps({'action':'update_hotwords','user_id':user,'arguments':{'entries':[{'word':'测试词'}]},'scopes':scopes}).encode()
            stamp=str(time.time());sig=hmac.new(b'k'*32,stamp.encode()+b'\n'+body,hashlib.sha256).hexdigest()
            return client.post('/api/internal/voice-mcp',content=body,headers={'X-Voice-Time':stamp,'X-Voice-Signature':sig})
        self.assertEqual(request(['voice:read']).status_code,403)
        self.assertEqual(request(['voice:read','voice:manage']).status_code,200)
        self.assertEqual(request(['voice:read','voice:manage'],'bob').status_code,200)
        self.assertEqual(len(v.read_action('hotwords',{'query':'测试词'},self.user)['items']),1)

    def test_llm_config_save_stays_private(self):
        path=m.BASE/'config.json';path.write_text('{"llm_model":"old"}');path.chmod(0o644)
        with patch.object(m,'CONFIG_PATH',path):
            m.save_user_config({'llm_model':'deepseek-flash'})
            self.assertEqual(path.stat().st_mode&0o777,0o600)
            self.assertEqual(m.load_user_config()['llm_model'],'deepseek-flash')
        self.assertEqual(m.DEFAULT_LLM_MODEL,'deepseek-flash')

    # ---- 自动情绪分析 ----
    def _ready(self,summary_at):
        """录音转写和纪要都已完成；summary_at 为纪要生成时间。"""
        v.update_job(self.jid,status='done',stage='done')
        with m.db() as c:
            c.execute("update recordings set asr_status='done',summary_status='done' where id=?",(self.rid,))
            if not c.execute('select 1 from transcript_segments where recording_id=?',(self.rid,)).fetchone():
                c.execute("insert into transcript_segments(id,recording_id,start_sec,end_sec,start_label,speaker,text) values(?,?,?,?,?,?,?)",
                          (str(uuid.uuid4()),self.rid,0,5,'00:00','0','我们比较关注上线周期'))
            c.execute("insert into summaries(id,recording_id,content,model,created_at) values(?,?,?,?,?)",(str(uuid.uuid4()),self.rid,'纪要','test',summary_at))

    def _emotion_jobs(self):
        with m.db() as c:return [dict(r) for r in c.execute("select * from voice_jobs where stage='emotion_only' order by created_at")]

    def test_auto_emotion_only_new_summaries_and_once(self):
        v.set_state('auto_emotion_since','2026-01-01 00:00:00')
        self._ready('2025-12-31 23:59:59')
        self.assertEqual(v.enqueue_auto_emotion(),[])  # 起点之前的历史纪要不自动补跑
        self._ready('2026-01-02 00:00:00')
        v.set_state('auto_emotion',False)
        self.assertEqual(v.enqueue_auto_emotion(),[])  # 开关关闭
        v.set_state('auto_emotion',True)
        self.assertEqual(v.enqueue_auto_emotion(),[self.rid])
        self.assertEqual(v.enqueue_auto_emotion(),[])  # 已排队不重复
        self.assertEqual(len(self._emotion_jobs()),1)

    def test_auto_emotion_waits_for_pipeline_job(self):
        v.set_state('auto_emotion_since','2026-01-01 00:00:00');self._ready('2026-01-02 00:00:00')
        with m.db() as c:c.execute("update voice_jobs set status='running',stage='title' where id=?",(self.jid,))
        self.assertEqual(v.enqueue_auto_emotion(),[])  # 命名/回写还在进行，等主流程结束

    def test_emotion_job_runs_existing_analysis_and_skips_existing(self):
        v.set_state('auto_emotion_since','2026-01-01 00:00:00');self._ready('2026-01-02 00:00:00')
        v.enqueue_auto_emotion();job=worker.claim();self.assertEqual(job['stage'],'emotion_only')
        with patch.object(m,'generate_emotion_analysis') as gen:
            v.run_job(job);gen.assert_called_once_with(self.rid,self.user)
        with m.db() as c:self.assertEqual(tuple(c.execute('select status,stage from voice_jobs where id=?',(job['id'],)).fetchone()),('done','done'))
        with m.db() as c:
            c.execute("insert into emotion_analyses(id,recording_id,content,model,acoustic_json,created_at,version,is_current) values(?,?,?,?,?,?,?,?)",
                      ('e1',self.rid,'# 对话情绪分析','emotion2vec_plus_large + test','{}',m.now(),1,1))
        with patch.object(m,'generate_emotion_analysis') as gen:
            self.assertFalse(v.run_emotion(self.rid,self.user));gen.assert_not_called()
        self.assertEqual(v.enqueue_auto_emotion(),[])

    def test_emotion_failure_is_bounded_and_waits_for_new_summary(self):
        v.set_state('auto_emotion_since','2026-01-01 00:00:00');self._ready('2026-01-02 00:00:00')
        v.enqueue_auto_emotion();job=worker.claim()
        statuses=[]
        for _ in range(3):
            worker.fail(job,RuntimeError('DeepSeek HTTP 401 Unauthorized'))
            statuses.append(self._emotion_jobs()[0]['status'])
        self.assertEqual(statuses,['retry','retry','failed'])  # 不会变成 blocked 长期占位
        self.assertEqual(v.enqueue_auto_emotion(),[])  # 同一份纪要失败后不自动重排
        self._ready('2099-01-01 00:00:00')
        self.assertEqual(v.enqueue_auto_emotion(),[self.rid])  # 新纪要生成后重新排队

    def test_reprocess_supersedes_queued_emotion(self):
        v.set_state('auto_emotion_since','2026-01-01 00:00:00');self._ready('2026-01-02 00:00:00')
        v.enqueue_auto_emotion();emotion_job=self._emotion_jobs()[0]['id']
        new_job=v.enqueue(self.rid,'alice',reset=True)
        self.assertNotEqual(new_job,emotion_job)
        self.assertEqual(self._emotion_jobs()[0]['status'],'failed')

    def test_emotion_read_action_acl_and_flags(self):
        v.set_state('auto_emotion_since','2026-01-01 00:00:00');self._ready('2026-01-02 00:00:00')
        result=v.read_action('emotion',{'recording_id':self.rid},self.user)
        self.assertEqual(result['status'],'not_started');self.assertIn('note',result)
        v.enqueue_auto_emotion()
        self.assertEqual(v.read_action('emotion',{'recording_id':self.rid},self.user)['status'],'queued')
        acoustic={'per_speaker':{'客户':{'count':2,'dominant':'中立','negative_ratio':0.5,'emotions':{'中立':1,'生气':1}}},
                  'segments':[{'start':0.0,'start_label':'00:00','speaker':'客户','emotion':'中立','score':0.9,'text':'a'},
                              {'start':6.0,'start_label':'00:06','speaker':'客户','emotion':'生气','score':0.7,'text':'b'}]}
        with m.db() as c:
            c.execute("insert into emotion_analyses(id,recording_id,content,model,acoustic_json,created_at,version,is_current) values(?,?,?,?,?,?,?,?)",
                      ('e1',self.rid,'# 对话情绪分析','emotion2vec_plus_large + test',json.dumps(acoustic,ensure_ascii=False),m.now(),1,1))
        result=v.read_action('emotion',{'recording_id':self.rid,'include_segments':True,'limit':1},self.user)
        self.assertEqual(result['status'],'done')
        self.assertEqual(result['analysis']['content'],'# 对话情绪分析')
        self.assertEqual(result['analysis']['per_speaker']['客户']['dominant'],'中立')
        self.assertEqual((len(result['segments']),result['has_more'],result['next_offset']),(1,True,1))
        self.assertNotIn('segments',v.read_action('emotion',{'recording_id':self.rid},self.user))
        self.assertEqual(v.read_action('recordings',{},self.user)['items'][0]['has_emotion_analysis'],1)
        self.assertEqual(v.read_action('detail',{'recording_id':self.rid},self.user)['emotion_status'],'done')
        with self.assertRaises(HTTPException):v.read_action('emotion',{'recording_id':self.rid},v.owner('bob'))

    # ---- 按客户命名 ----
    def _titled(self,title='2023-11-15｜旧主题',remote=None):
        """旧规则下已命名并回写过的录音，主流程任务已结束。"""
        v.source_update(self.sid,generated_title=title,remote_applied_title=remote)
        with m.db() as c:
            c.execute("update recordings set title=?,asr_status='done',summary_status='done' where id=?",(title,self.rid))
            c.execute("update voice_jobs set status='done',stage='done'")

    @staticmethod
    def _found(status='客户',name='帕萨思'):
        async def fake(rid,user):return {'customer_status':status,'customer_name':name,'customer_candidate':'','customer_evidence':'证据'}
        return fake

    def test_customer_classification_uses_roster(self):
        v.update_hotwords({'entries':[{'word':'帕萨思','kind':'客户简称','aliases':['帕萨斯','星宇帕萨思']},{'word':'企业'}]},self.user)
        with m.db() as c:roster=v.customer_roster(c)
        corpus='今天和帕萨斯讨论，另外提到一家新公司澳蒙'
        r=v.classify_customer({'type':'客户','customer':'帕萨斯'},corpus,roster)
        self.assertEqual((r['customer_status'],r['customer_name'],r['customer_candidate']),('客户','帕萨思','帕萨斯'))
        r=v.classify_customer({'type':'客户','customer':'澳蒙'},corpus,roster)
        self.assertEqual((r['customer_status'],r['customer_name'],r['customer_candidate']),('待确认','','澳蒙'))
        self.assertEqual(v.classify_customer({'type':'客户','customer':'没出现过'},corpus,roster)['customer_status'],'无法判断')
        r=v.classify_customer({'type':'客户','customer':'兴宇帕萨思'},corpus,roster)  # 带前缀的写法归并到客户类标准词
        self.assertEqual((r['customer_status'],r['customer_name']),('客户','帕萨思'))
        self.assertEqual(v.roster_match('企业服务',roster),None)  # 普通术语不做包含归并
        v.update_hotwords({'entries':[{'word':'泛微'}]},self.user)  # 软件厂商在热词库里也不进客户名册
        with m.db() as c:roster=v.customer_roster(c)
        self.assertEqual(v.classify_customer({'type':'客户','customer':'泛微'},'对接泛微OA',roster)['customer_status'],'待确认')
        self.assertEqual(v.classify_customer({'type':'内部','customer':'帕萨思'},corpus,roster)['customer_status'],'内部')
        self.assertEqual(v.roster_candidates(corpus,roster),[{'name':'帕萨思','count':1}])
        # 名册登记后无需等缓存过期
        v.update_hotwords({'entries':[{'word':'澳蒙','kind':'客户简称'}]},self.user)
        with m.db() as c:roster=v.customer_roster(c)
        self.assertEqual(v.classify_customer({'type':'客户','customer':'澳蒙'},corpus,roster)['customer_status'],'客户')

    def _speak(self,rid,talk,status=None,customer=''):
        """给录音写入按说话人分段的转写；status 不为空时同时登记一条钉钉来源和它的客户识别结果。"""
        with m.db() as c:
            start=0
            for speaker,secs in talk:
                c.execute('insert into transcript_segments(id,recording_id,start_sec,end_sec,start_label,speaker,speaker_name,text) values(?,?,?,?,?,?,?,?)',
                          (str(uuid.uuid4()),rid,start,start+secs,'00:00',speaker,speaker,'讨论项目进度和下一步安排，'*10))
                start+=secs
            if status:
                c.execute('''insert into recording_sources(id,profile,source_uuid,owner_id,source_title,recording_id,customer_status,customer_name,created_at,updated_at)
                             values(?,?,?,?,?,?,?,?,?,?)''',(str(uuid.uuid4()),'profile',rid,'alice','x',rid,status,customer,m.now(),m.now()))

    def test_speaker_hints_name_customer_without_company_in_transcript(self):
        v.update_hotwords({'entries':[{'word':'布拉诺','kind':'客户简称'},{'word':'帕萨思','kind':'客户简称'},{'word':'辉泰','kind':'客户简称'}]},self.user)
        self._speak('past-bln',[('史琦',600),('alice',200)],'客户','布拉诺')
        self._speak('past-weekly',[('杨小天',300),('alice',900)],'内部')   # 内部会议里发过言：本公司同事
        self._speak('past-ht',[('帕萨思王珺',150),('alice',3000)],'客户','辉泰')  # 发言占比太低：多半是声纹误认
        self._speak(self.rid,[('史琦',900),('alice',600),('杨小天',400),('帕萨思王珺',400),('路人',20)])  # 杨小天、王珺各占 17%
        with m.db() as c:
            roster=v.customer_roster(c);hints=v.speaker_hints(c,self.rid,roster)
        self.assertEqual([(h['speaker'],h['past_customers'],h['name_prefix'],h['reliable']) for h in hints],
                         [('史琦',{'布拉诺':1},'',True),('帕萨思王珺',{},'帕萨思',True)])
        corpus='讨论项目管理系统的功能和需求'
        r=v.classify_customer({'type':'客户','customer':'布拉诺','evidence':'声纹：史琦'},corpus,roster,hints[:1])
        self.assertEqual((r['customer_status'],r['customer_name']),('客户','布拉诺'));self.assertIn('声纹推断（史琦）',r['customer_evidence'])
        # 两条可靠线索指向不同客户时谁也不信
        r=v.classify_customer({'type':'客户','customer':'布拉诺'},corpus,roster,hints)
        self.assertEqual((r['customer_status'],r['customer_candidate']),('待确认','布拉诺'))
        # 没有声纹线索、原文也没出现的名册客户只记待确认，不进标题
        self.assertEqual(v.classify_customer({'type':'客户','customer':'帕萨思'},corpus,roster)['customer_status'],'待确认')
        self.assertEqual(v.classify_customer({'type':'客户','customer':'帕萨思'},'今天和帕萨思开会',roster)['customer_status'],'客户')
        # 以往出现在两家客户的录音里：线索不可靠
        self._speak('past-ht2',[('史琦',600)],'客户','辉泰')
        with m.db() as c:hints=v.speaker_hints(c,self.rid,v.customer_roster(c))
        self.assertEqual((hints[0]['past_customers'],hints[0]['reliable']),({'布拉诺':1,'辉泰':1},False))
        self.assertEqual(v.classify_customer({'type':'客户','customer':'布拉诺'},corpus,roster,hints[:1])['customer_status'],'待确认')

    def test_identify_customer_sends_speaker_hints(self):
        v.update_hotwords({'entries':[{'word':'布拉诺','kind':'客户简称'}]},self.user)
        self._speak('past-bln',[('史琦',600)],'客户','布拉诺')
        self._speak(self.rid,[('史琦',900),('alice',600)])
        sent={}
        class Resp:
            def raise_for_status(self):pass
            def json(self):return {'choices':[{'message':{'content':'{"type":"客户","customer":"布拉诺","evidence":"声纹：史琦"}'}}]}
        class Client:
            def __init__(self,**kw):pass
            async def __aenter__(self):return self
            async def __aexit__(self,*a):pass
            async def post(self,url,headers,json):sent.update(json);return Resp()
        import asyncio,httpx
        with patch.object(m,'get_llm_config',return_value=('k','https://llm.example.com','model')),patch.object(httpx,'AsyncClient',Client):
            r=asyncio.run(v.identify_customer(self.rid,self.user))
        material=json.loads(sent['messages'][1]['content'])
        self.assertEqual(material['speaker_hints'][0]['speaker'],'史琦')
        self.assertEqual((r['customer_status'],r['customer_name']),('客户','布拉诺'))

    def test_compose_title_variants(self):
        s=v.get_source(self.sid)
        s.update(customer_status='客户',customer_name='瑞普')
        self.assertEqual(v.compose_title(s,'瑞普AI建设一期方案汇报'),'2023-11-15｜瑞普｜AI建设一期方案汇报')
        s.update(customer_status='内部',customer_name='')
        self.assertEqual(v.compose_title(s,'销售周会复盘'),'2023-11-15｜内部｜销售周会复盘')
        for status in ('待确认','无法判断','识别失败',None):
            s.update(customer_status=status)
            self.assertEqual(v.compose_title(s,'销售周会复盘'),'2023-11-15｜销售周会复盘')

    def test_retitle_existing_recording_with_customer(self):
        self._titled(remote='旧主题')
        self.assertEqual(v.requeue_customer_titles(self.user)['queued'],1)
        job=worker.claim();self.assertEqual(job['stage'],'customer')
        with patch.object(v,'identify_customer',self._found()),patch.object(v,'basic',side_effect=[{'title':'旧主题'},{'title':'帕萨思｜旧主题'}]),patch.object(v,'dws') as cmd:
            v.run_job(job)
        cmd.assert_called_once();self.assertIn('帕萨思｜旧主题',cmd.call_args.args)
        with m.db() as c:
            self.assertEqual(tuple(c.execute('select title,tag from recordings where id=?',(self.rid,)).fetchone()),('2023-11-15｜帕萨思｜旧主题','帕萨思'))
            self.assertEqual(c.execute('select new_title from voice_title_history where recording_id=?',(self.rid,)).fetchone()[0],'2023-11-15｜帕萨思｜旧主题')
        src=v.get_source(self.sid)
        self.assertEqual((src['remote_applied_title'],src['title_theme'],src['customer_name']),('帕萨思｜旧主题','旧主题','帕萨思'))
        self.assertEqual(v.read_action('detail',{'recording_id':self.rid},self.user)['source']['customer_status'],'客户')

    def test_customer_tag_follows_auto_result_but_keeps_manual(self):
        def tag():
            with m.db() as c:return c.execute('select tag from recordings where id=?',(self.rid,)).fetchone()[0]
        res=lambda status,name:{'customer_status':status,'customer_name':name,'customer_candidate':'','customer_evidence':''}
        v.store_customer(v.get_source(self.sid),res('客户','泛微'));self.assertEqual(tag(),'泛微')
        v.store_customer(v.get_source(self.sid),res('无法判断',''));self.assertEqual(tag(),'钉钉听记')  # 自动写入的旧客户名退回
        v.store_customer(v.get_source(self.sid),res('客户','慷梭'));self.assertEqual(tag(),'慷梭')
        with m.db() as c:c.execute("update recordings set tag='人工填写' where id=?",(self.rid,))
        v.store_customer(v.get_source(self.sid),res('客户','多摩川'));self.assertEqual(tag(),'人工填写')

    # ---- 企业微信通知 ----
    def _notify_ready(self,since='2000-01-01T00:00:00+08:00'):
        (m.BASE/'private/crm-notify.json').write_text(json.dumps({'url':'https://crm.example.com/api/notify/me','token':'aicrm_secret_token_value'}))
        v.set_state('notify_since',since)
        v.source_update(self.sid,customer_status='客户',customer_name='多摩川')
        with m.db() as c:
            c.execute("update recordings set title='2023-11-15｜多摩川｜现场调研',asr_status='done',summary_status='done',duration_label='00:22:12' where id=?",(self.rid,))
            c.execute("insert into summaries(id,recording_id,content,model,created_at,version,is_current) values('s1',?,?,'m',?,1,1)",
                      (self.rid,'# 会议纪要\n\n## 会议信息\n- **主题**：调研\n\n## 一句话概览\n本次**现场调研**围绕追溯展开。\n\n## 复盘\n- 细节',m.now()))

    class _Resp:
        def __init__(self,code,body):self.status_code=code;self._body=body;self.text=json.dumps(body,ensure_ascii=False)
        def json(self):return self._body

    def test_notify_done_once_for_new_recording(self):
        self._notify_ready();calls=[]
        import httpx
        def fake(url,json,headers,timeout):calls.append((url,json,headers));return self._Resp(200,{'ok':True,'duplicate':False,'receipt':'已接收'})
        with patch.object(httpx,'post',fake):
            self.assertEqual(v.notify_done(self.rid),'ok')
            self.assertIsNone(v.notify_done(self.rid))  # 同一条录音只通知一次
        self.assertEqual(len(calls),1)
        url,body,headers=calls[0]
        self.assertEqual((url,body['source'],body['key'],headers['Authorization']),
                         ('https://crm.example.com/api/notify/me','录音',f'done:{self.rid}','Bearer aicrm_secret_token_value'))
        self.assertEqual(body['text'],'处理完成：2023-11-15｜多摩川｜现场调研\n录音 11-15 06:13 · 时长 00:22:12 · 客户：多摩川\n概览：本次现场调研围绕追溯展开。')
        with m.db() as c:
            self.assertEqual(c.execute("select message from audit where category='wecom.notify'").fetchone()[0],'已发企业微信通知：2023-11-15｜多摩川｜现场调研')

    def test_notify_skips_old_recordings_unconfigured_and_switched_off(self):
        self._notify_ready(since='2999-01-01T00:00:00+08:00')
        import httpx
        with patch.object(httpx,'post') as post:
            self.assertIsNone(v.notify_done(self.rid))  # 上线前建的录音不通知
            v.set_state('notify_since','2000-01-01T00:00:00+08:00');v.set_state('notify_wecom',False)
            self.assertIsNone(v.notify_done(self.rid))  # 关掉通知
            v.set_state('notify_wecom',True);(m.BASE/'private/crm-notify.json').unlink()
            self.assertEqual(v.notify_done(self.rid),'skipped')  # 没配置：记一笔“跳过”，以后补配也不补发
            (m.BASE/'private/crm-notify.json').write_text(json.dumps({'url':'u','token':'t'}))
            self.assertIsNone(v.notify_done(self.rid))
        post.assert_not_called()

    def test_send_notification_errors_never_raise_or_leak_token(self):
        self._notify_ready()
        import httpx
        with patch.object(httpx,'post',side_effect=httpx.ConnectError('boom https://crm.example.com/x?token=aicrm_secret_token_value')):
            status,detail=v.send_notification('hi','k')
        self.assertEqual(status,'fail');self.assertNotIn('aicrm_secret_token_value',detail)
        with patch.object(httpx,'post',return_value=self._Resp(422,{'ok':False,'error':'李成豹 还没配企微 userid'})):
            self.assertEqual(v.send_notification('hi','k'),('fail','HTTP 422：李成豹 还没配企微 userid'))
        with patch.object(httpx,'post',return_value=self._Resp(200,{'ok':True,'duplicate':True,'receipt':'未重复发送'})):
            self.assertEqual(v.send_notification('x'*900,'k')[0],'duplicate')

    def test_worker_failure_notifies_once_but_not_retries_or_emotion(self):
        self._notify_ready();calls=[]
        import httpx
        fake=lambda url,json,headers,timeout:calls.append(json) or self._Resp(200,{'ok':True})
        with patch.object(httpx,'post',fake):
            v.update_job(self.jid,status='running',stage='writeback',attempt=0)
            worker.fail({'id':self.jid},RuntimeError('钉钉接口超时'))  # 第 1 次失败：还会重试，不通知
            self.assertEqual(calls,[])
            v.update_job(self.jid,status='running',attempt=3)
            worker.fail({'id':self.jid},RuntimeError('钉钉接口超时'))  # 第 4 次：失败，通知
            worker.fail({'id':self.jid},RuntimeError('钉钉接口超时'))  # 同一任务同一状态不再发
            self.assertEqual(len(calls),1)
            self.assertEqual(calls[0]['text'],'录音处理失败：2023-11-15｜多摩川｜现场调研\n卡在：回写钉钉标题\n原因：钉钉接口超时')
            v.update_job(self.jid,status='running',stage=v.EMOTION_STAGE,attempt=5)
            worker.fail({'id':self.jid},RuntimeError('情绪分析失败'))
            self.assertEqual(len(calls),1)

    def test_run_job_end_triggers_done_notification(self):
        self._titled(remote='旧主题')
        v.requeue_customer_titles(self.user);job=worker.claim()
        with patch.object(v,'identify_customer',self._found()),patch.object(v,'basic',side_effect=[{'title':'旧主题'},{'title':'帕萨思｜旧主题'}]),\
             patch.object(v,'dws'),patch.object(v,'notify_done') as done:
            v.run_job(job)
        done.assert_called_once_with(self.rid)

    def test_recordings_list_orders_by_recorded_time(self):
        with m.db() as c:
            c.execute("update recordings set updated_at='2099-01-01 00:00:00' where id=?",(self.rid,))  # 刚改过标题
            c.execute('''insert into recordings(id,title,filename,file_path,meeting_type,owner_id,duration,duration_label,asr_status,summary_status,created_at,updated_at)
              values('upload','网页上传','a.mp3','/x','内部会议','alice',1,'00:00:01','done','done','2024-01-01 09:00:00','2024-01-01 09:00:00')''')
        client=TestClient(m.app)
        m.app.dependency_overrides[m.current_user]=lambda:self.user
        try:items=client.get('/api/recordings').json()
        finally:m.app.dependency_overrides.clear()
        self.assertEqual([i['id'] for i in items],['upload',self.rid])  # 2024 年上传的排在 2023 年钉钉录音之前
        self.assertEqual(items[1]['recorded_at'],'2023-11-15 06:13:20')

    def test_retitle_keeps_manual_local_title(self):
        self._titled()
        with m.db() as c:c.execute('update recordings set title=? where id=?',('我手工改的',self.rid))
        v.requeue_customer_titles(self.user);job=worker.claim()
        with patch.object(v,'identify_customer',self._found()),patch.object(v,'dws') as cmd:
            with self.assertRaises(v.TitleConflict):v.run_job(job)
            cmd.assert_not_called()
        with m.db() as c:self.assertEqual(c.execute('select title from recordings where id=?',(self.rid,)).fetchone()[0],'我手工改的')

    def test_requeue_skips_locked_and_revives_conflict(self):
        self._titled()
        with m.db() as c:c.execute("update voice_jobs set stage='writeback',status='conflict',error='钉钉标题已被手工修改'")
        self.assertEqual(v.requeue_customer_titles(self.user)['queued'],1)
        with m.db() as c:self.assertEqual(tuple(c.execute('select stage,status from voice_jobs where id=?',(self.jid,)).fetchone()),('customer','queued'))
        with m.db() as c:c.execute("update voice_jobs set status='done'")
        v.source_update(self.sid,title_locked=1)
        result=v.requeue_customer_titles(self.user)
        self.assertEqual((result['queued'],result['skipped'][0]['reason']),(0,'标题已锁定'))
        self.assertEqual(v.requeue_customer_titles(self.user,['missing'])['skipped'][-1]['reason'],'不是本人同步的钉钉录音')

    def test_customer_failure_does_not_block_title(self):
        self._titled()
        with m.db() as c:c.execute("update voice_jobs set stage='customer',status='queued',attempt=0")
        v.set_state('writeback_enabled',False)
        async def boom(rid,user):raise RuntimeError('HTTP 402')
        with patch.object(v,'identify_customer',boom):
            with self.assertRaises(RuntimeError):v.run_job(worker.claim())  # 前两次按任务重试
            with m.db() as c:c.execute("update voice_jobs set status='queued',attempt=2")
            v.run_job(worker.claim())
        self.assertEqual(v.get_source(self.sid)['customer_status'],'识别失败')
        with m.db() as c:self.assertEqual(c.execute('select title from recordings where id=?',(self.rid,)).fetchone()[0],'2023-11-15｜旧主题')

    def test_dingtalk_ai_title_after_placeholder_is_not_manual(self):
        with m.db() as c:c.execute("update recording_sources set source_title='2023-11-15 06:13:20 文件' where id=?",(self.sid,))
        self._titled('2023-11-15｜新主题')
        with patch.object(v,'basic',side_effect=[{'title':'11-15 钉钉自己起的名'},{'title':'新主题'}]),patch.object(v,'dws') as cmd:
            v.writeback(v.get_source(self.sid),self.user);cmd.assert_called_once()
        with m.db() as c:c.execute("update recording_sources set source_title='Original',remote_applied_title=null where id=?",(self.sid,))
        with patch.object(v,'basic',return_value={'title':'11-15 我自己改的'}),patch.object(v,'dws') as cmd:
            with self.assertRaises(v.TitleConflict):v.writeback(v.get_source(self.sid),self.user)  # 原标题不是占位名：仍按手工修改处理
            cmd.assert_not_called()

    def test_scan_follows_dingtalk_rename_of_placeholder_only(self):
        v.add_source({'taskUuid':'later','title':'2023-11-16 10:00:00 文件','startTime':1700100000000})
        v.add_source({'taskUuid':'later','title':'11-16 钉钉AI标题'})
        v.add_source({'taskUuid':'later','title':'11-16 之后又改了'})  # 已不是占位名，不再跟随
        with m.db() as c:self.assertEqual(c.execute("select source_title from recording_sources where source_uuid='later'").fetchone()[0],'11-16 钉钉AI标题')

    def test_retitle_bridge_requires_manage(self):
        client=TestClient(m.app)
        def request(scopes,args):
            body=json.dumps({'action':'retitle','user_id':'alice','arguments':args,'scopes':scopes}).encode()
            stamp=str(time.time());sig=hmac.new(b'k'*32,stamp.encode()+b'\n'+body,hashlib.sha256).hexdigest()
            return client.post('/api/internal/voice-mcp',content=body,headers={'X-Voice-Time':stamp,'X-Voice-Signature':sig})
        self.assertEqual(request(['voice:read'],{}).status_code,403)
        self.assertEqual(request(['voice:read','voice:manage'],{'recording_ids':'x'}).status_code,400)
        self.assertEqual(request(['voice:read','voice:manage'],{'recording_ids':[self.rid]}).status_code,200)


if __name__=='__main__':unittest.main()
