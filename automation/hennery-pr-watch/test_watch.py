import copy
import json
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest import mock

import watch as w
import policy
import source


A='a'*40
B='b'*40


def pr():
    return {'number':42,'title':'Fix','url':'https://github.com/example/project/pull/42',
        'state':'open','draft':False,'author':'operator','head':A,'branch':'fix/test','fork':'operator/project',
        'base_ref':'main','base_sha':B,'mergeable':True,'merge_state':'clean','review_decision':'REVIEW_REQUIRED',
        'labels':[],'assignees':['qa-reviewer'],'comments':[],'reviews':[],'review_comments':[],
        'threads':[],'checks':[],'statuses':[],'runs':[]}


class Source:
    def __init__(self):self.pr=pr();self.calls=[]
    def call(self,args):
        self.calls.append(copy.deepcopy(args))
        if args['action']=='snapshot':return {'schema_version':1,'repo':'example/project','author':'operator','prs':[copy.deepcopy(self.pr)]}
        if args['action']=='prepare':return {'head':args['head'],'job':args['job'],'cwd':'/work/job-'+args['job']}
        if args['action']=='cleanup':return {'status':'removed_clean_published_worktree'}
        raise AssertionError(args)


class Remote:
    def __init__(self,src):
        self.src=src;self.calls=[];self.ops={};self.sessions={};self.lost=None;self.running=False
        self.waiting=False;self.bad_report=False;self.push=False;self.mismatch=False;self.truncated=False
    def call(self,name,args):
        args=copy.deepcopy(args);self.calls.append((name,args))
        if name in {'session_create','session_prompt','session_close','session_cancel'}:
            key=args['request_key']
            if key not in self.ops:
                sid=args.get('session_id','s'+str(len(self.sessions)+1))
                if name=='session_create':
                    self.sessions[sid]={'session_id':sid,'host_id':args['host_id'],'hat_id':'worker-hat','cwd':args['cwd'],'agent':args['agent'],'config':args['config'],'open_turn_id':None,
                        'work':{'current_turn_id':None,'last_turn':{'turn_id':'t1'},'queue':{'operator':0,'delegation':0,'external':0}}}
                if name=='session_prompt' and self.push:self.src.pr['head']=B
                self.ops[key]={'operation_id':'op'+str(len(self.ops)+1),'session_id':sid,'turn_id':'t1' if name=='session_prompt' else None,
                    'state':'running' if self.running and name=='session_prompt' else 'completed'}
            if self.lost==name:
                self.lost=None;raise w.Problem('network_result_unknown')
            return copy.deepcopy(self.ops[key])
        if name=='operation_get':return copy.deepcopy(self.ops[args['request_key']])
        if name=='session_get':
            result=copy.deepcopy(self.sessions[args['session_id']])
            if self.mismatch:result['hat_id']='different'
            return {'session':result}
        if name=='session_wait':return {'waiting_on_operator':self.waiting}
        if name=='session_read':
            report={'schema_version':1,'pr':42,'status':'pushed' if self.push else 'waiting_external',
                'head_after':self.src.pr['head'],'summary':'Current code handled; waiting for reviewer','next_action':'Reviewer must review',
                'tests':'No code changes; no local tests needed','evidence':[]}
            text='No report' if self.bad_report else '```json\n'+json.dumps(report)+'\n```'
            item={'id':'final','version':1,'kind':'message','turn_id':'t1','text':text}
            if args.get('item_id'):
                return {'version':1,'item_json':json.dumps(item),'next_offset':None}
            if self.truncated:item['text']='excerpt'
            return {'items':[item],'next_cursor':None,'content_truncated':self.truncated}
        raise AssertionError(name)


class Inbox:
    def __init__(self):self.rows={}
    def enqueue(self,key,text,kind):
        if key in self.rows and self.rows[key]!=(text,kind):raise AssertionError('changed duplicate')
        self.rows[key]=(text,kind)


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.src=Source();self.remote=Remote(self.src);self.inbox=Inbox();self.state={};self.saved=[];self.now=1000
        self.c={'repo':'example/project','fork':'operator/project','author':'operator','origin':'https://collector.example',
            'host_id':'worker-host','hat_id':'worker-hat','agent':'claude','enabled':True,'poll_seconds':300,
            'public_status_file':str(Path(self.tmp.name)/'index/status.json'),
            'assistant':{'host_id':'boss','hat_id':'boss-hat','workers':[{'host_id':'worker-host','hat_id':'worker-hat','roots':['/work'],'agents':['claude']}]}}
        self.watch=w.Watch(self.c,self.state,self.src,self.remote,self.inbox,lambda s:self.saved.append(copy.deepcopy(s)),lambda:self.now)

    def test_initial_triage_completes_once_even_with_other_assignees(self):
        self.assertEqual(self.watch.tick(),'worker_finished')
        self.assertIsNone(self.state['active'])
        self.assertEqual(len(self.remote.sessions),1)
        self.assertEqual(self.watch.tick(),'idle')
        self.assertEqual(len(self.remote.sessions),1)
        self.assertEqual(self.state['prs']['42']['report']['status'],'waiting_external')

    def test_unchanged_polls_do_not_launch_a_model(self):
        self.watch.tick();before=len(self.remote.sessions)
        for _ in range(10):
            self.now+=301;self.assertEqual(self.watch.tick(),'idle')
        self.assertEqual(len(self.remote.sessions),before)

    def test_new_review_comment_triggers_once_and_own_reply_does_not(self):
        self.watch.tick()
        self.src.pr['comments']=[{'id':1,'author':'reviewer','body':'Please fix','updated_at':'t1'}]
        self.now+=301;self.watch.tick();self.assertEqual(len(self.remote.sessions),2)
        self.src.pr['comments'].append({'id':2,'author':'operator','body':'Fixed','updated_at':'t2'})
        self.now+=301;self.assertEqual(self.watch.tick(),'idle')
        self.assertEqual(len(self.remote.sessions),2)

    def test_edited_feedback_triggers_again_but_ci_success_does_not(self):
        self.src.pr['comments']=[{'id':1,'author':'reviewer','body':'Please fix','updated_at':'t1'}]
        self.watch.tick();self.src.pr['comments'][0].update(body='Please also fix this',updated_at='t2')
        self.now+=301;self.watch.tick();self.assertEqual(len(self.remote.sessions),2)
        self.src.pr['checks']=[{'id':1,'name':'test','status':'COMPLETED','conclusion':'SUCCESS'}]
        self.now+=301;self.assertEqual(self.watch.tick(),'idle')

    def test_confirmed_conflict_and_failed_check_are_distinct_author_events(self):
        self.watch.tick();self.src.pr.update(mergeable=False,merge_state='dirty')
        self.now+=301;self.watch.tick();self.assertEqual(len(self.remote.sessions),2)
        self.src.pr['checks']=[{'id':2,'name':'test','status':'COMPLETED','conclusion':'FAILURE','completed_at':'t1'}]
        self.now+=301;self.watch.tick();self.assertEqual(len(self.remote.sessions),3)

    def test_unresolved_threads_use_opaque_node_ids_with_large_database_ids(self):
        value=pr();ident=2**34
        value['threads']=[{'isResolved':False,'comments':{'nodes':[{'id':'opaque-root'}]}}]
        value['review_comments']=[{'id':ident,'node_id':'opaque-root','author':'reviewer','body':'Fix','updated_at':'t1'},
            {'id':ident+1,'node_id':'opaque-reply','in_reply_to_id':ident,'author':'reviewer','body':'More detail','updated_at':'t2'}]
        self.assertEqual(len(policy.events(value,'operator')),2)
        value['threads'][0]['isResolved']=True
        self.assertEqual(policy.events(value,'operator'),{})

    def test_missing_approval_and_qa_are_external_waits_not_repeat_jobs(self):
        self.watch.tick();self.src.pr['labels']=['needs-qa','needs-triage']
        self.src.pr['runs']=[{'status':'completed','conclusion':'action_required'}]
        self.now+=301;self.assertEqual(self.watch.tick(),'idle')
        result=policy.classify(self.src.pr,{})
        self.assertEqual(result['state'],'waiting_external')
        self.assertIn('maintainer must authorize workflows',result['reasons'])

    def test_fork_approval_hold_does_not_dispatch_for_startup_failures(self):
        self.watch.tick()
        started = len(self.remote.sessions)
        self.src.pr['runs'] = [{'status':'action_required', 'conclusion':None, 'check_suite_id':100}]
        self.src.pr['checks'] = [{'id':3, 'name':'build', 'status':'COMPLETED',
            'conclusion':'STARTUP_FAILURE', 'completed_at':'t1', 'check_suite_id':100}]
        self.now += 301
        self.assertEqual(self.watch.tick(), 'idle')
        self.assertEqual(len(self.remote.sessions), started)
        self.assertEqual(policy.classify(self.src.pr, {})['state'], 'waiting_external')

        self.src.pr['checks'].append({'id':4, 'name':'test', 'status':'COMPLETED',
            'conclusion':'STARTUP_FAILURE', 'completed_at':'t2', 'check_suite_id':200})
        self.now += 301
        self.watch.tick()
        self.assertEqual(len(self.remote.sessions), started + 1)
        result = policy.classify(self.src.pr, {'review-key':'Relevant review feedback'})
        self.assertEqual(result['state'], 'needs_action')
        self.assertEqual(result['reasons'],
            ['Relevant review feedback', 'maintainer must authorize workflows'])

        self.src.pr['runs'] = [{'status':'completed', 'conclusion':'failure'}]
        self.now += 301
        self.watch.tick()
        self.assertEqual(len(self.remote.sessions), started + 2)

    def test_draft_and_real_in_progress_hold_are_skipped(self):
        self.src.pr['draft']=True;self.assertEqual(self.watch.tick(),'idle')
        self.src.pr['draft']=False;self.src.pr['labels']=['in-progress'];self.now+=301
        self.assertEqual(self.watch.tick(),'idle');self.assertFalse(self.remote.sessions)

    def test_lost_create_response_replays_exact_intent_after_restart(self):
        self.remote.lost='session_create'
        with self.assertRaises(w.Problem):self.watch.tick()
        first=[args for name,args in self.remote.calls if name=='session_create'][0]
        self.assertIn('create',self.saved[-1]['active']['commands'])
        restarted=w.Watch(self.c,self.state,self.src,self.remote,self.inbox,self.watch.save,lambda:self.now)
        self.assertEqual(restarted.tick(),'worker_finished')
        self.assertEqual([args for name,args in self.remote.calls if name=='session_create'],[first,first])
        self.assertEqual(len(self.remote.sessions),1)

    def test_lost_prompt_response_never_submits_a_second_turn_with_new_key(self):
        self.remote.lost='session_prompt'
        with self.assertRaises(w.Problem):self.watch.tick()
        command=copy.deepcopy(self.state['active']['commands']['prompt']['args'])
        self.watch.tick()
        self.assertEqual([args for name,args in self.remote.calls if name=='session_prompt'],[command,command])

    def test_self_generated_push_does_not_make_another_job(self):
        self.remote.push=True;self.watch.tick();self.assertEqual(self.state['prs']['42']['head'],B)
        self.now+=301;self.assertEqual(self.watch.tick(),'idle');self.assertEqual(len(self.remote.sessions),1)

    def test_waiting_permission_does_not_launch_duplicate_or_cancel(self):
        self.remote.running=True;self.remote.waiting=True
        self.assertEqual(self.watch.tick(),'waiting_on_operator')
        self.now+=10000;self.assertEqual(self.watch.tick(),'waiting_on_operator')
        self.assertEqual(len(self.remote.sessions),1)
        self.assertFalse(any(name=='session_cancel' for name,_ in self.remote.calls))
        self.assertEqual(len(self.inbox.rows),1)

    def test_timeout_cancels_only_original_exact_turn(self):
        self.remote.running=True;self.watch.tick();self.now+=10000
        self.assertEqual(self.watch.tick(),'needs_operator')
        cancel=[args for name,args in self.remote.calls if name=='session_cancel']
        self.assertEqual(cancel[0]['turn_id'],'t1')
        self.watch.tick();self.assertEqual(len([1 for name,_ in self.remote.calls if name=='session_cancel']),1)

    def test_wrong_hat_cannot_receive_the_job_prompt(self):
        self.remote.mismatch=True;self.assertEqual(self.watch.tick(),'needs_operator')
        self.assertFalse(any(name=='session_prompt' for name,_ in self.remote.calls))

    def test_missing_report_stops_without_an_automatic_retry(self):
        self.remote.bad_report=True;self.assertEqual(self.watch.tick(),'needs_operator')
        self.watch.tick();self.assertEqual(len(self.remote.sessions),1)

    def test_explicit_auto_mode_is_confirmed_before_sending_the_brief(self):
        self.remote.running=True;self.watch.tick()
        create=next(args for name,args in self.remote.calls if name=='session_create')
        self.assertEqual(create['config'],{'mode':'auto'})
        job=self.state['active'];self.remote.sessions[job['session_id']]['config']['mode']='bypassPermissions'
        self.assertEqual(self.watch.tick(),'needs_operator')
        self.assertEqual(job['error'],'worker_permission_mode_mismatch')

    def test_operator_full_access_default_is_sent_and_confirmed(self):
        self.c['agent_config']={'mode':'bypassPermissions'}
        self.assertEqual(self.watch.tick(),'worker_finished')
        create=next(args for name,args in self.remote.calls if name=='session_create')
        self.assertEqual(create['config'],{'mode':'bypassPermissions'})

    def test_mode_change_does_not_rewrite_an_admitted_job(self):
        self.remote.running=True;self.watch.tick();job=self.state['active']
        job.pop('agent_config') # Job from the previous package version.
        self.c['agent_config']={'mode':'bypassPermissions'}
        self.assertEqual(self.watch.tick(),'running')
        self.assertEqual(job['agent_config'],{'mode':'auto'})
        self.assertEqual(len(self.remote.sessions),1)

    def test_long_pre_prompt_outage_does_not_cancel_newly_admitted_work(self):
        self.remote.running=True;self.watch.snapshot()
        job={'id':'fixture','pr':self.src.pr,'events':{},'started_at':self.now-20000,'commands':{}}
        self.state['active']=job
        self.assertEqual(self.watch.tick(),'running')
        self.assertEqual(job['prompt_started_at'],self.now)
        self.assertFalse(any(name=='session_cancel' for name,_ in self.remote.calls))

    def test_worker_first_brief_survives_restart_between_create_and_prompt(self):
        self.remote.lost='session_create'
        with self.assertRaisesRegex(w.Problem,'network_result_unknown'):
            self.watch.tick()
        durable=self.saved[-1]
        original=durable['active']['first_brief']
        self.assertIn('Configured scope and job reference',original)
        self.assertIn('create',durable['active']['commands'])
        recreated=w.Watch(self.c,durable,self.src,self.remote,self.inbox,lambda _:None,lambda:self.now)
        recreated.brief=lambda _:self.fail('recomputed a saved first brief')
        self.assertEqual(recreated.tick(),'worker_finished')
        prompts=[args for name,args in self.remote.calls if name=='session_prompt']
        self.assertEqual([prompt['text'] for prompt in prompts],[original])
        self.assertEqual(len(self.remote.sessions),1)

    def failed_worker(self):
        self.remote.running=True;self.watch.tick()
        job=self.state['active'];job['error']='worker_operation_failed'
        op=self.remote.ops[job['commands']['prompt']['args']['request_key']];op['state']='completed';op['outcome']='failed'
        return job,op

    def test_recovery_requires_confirmed_failed_terminal_receipt(self):
        job,op=self.failed_worker();op['state']='running'
        with self.assertRaisesRegex(w.Problem,'not_failed_terminal'):
            self.watch.recover(42,'Authentication restored','recovery-1')
        self.assertIs(self.state['active'],job)
        self.assertFalse(any(name=='session_close' for name,_ in self.remote.calls))

    def test_completed_prompt_receipt_with_failed_turn_is_not_a_success(self):
        job,_=self.failed_worker();job.pop('error')
        self.assertEqual(self.watch.tick(),'needs_operator')
        self.assertEqual(job['error'],'worker_turn_failed')
        self.assertFalse(any(name=='session_read' for name,_ in self.remote.calls))

    def test_recovery_preserves_old_job_and_queues_once(self):
        job,_=self.failed_worker()
        self.assertEqual(self.watch.recover(42,'Authentication restored','recovery-1')['status'],'queued')
        self.assertIsNone(self.state['active']);self.assertEqual(self.state['history'][-1],job)
        self.assertEqual(self.watch.recover(42,'Authentication restored','recovery-1')['status'],'already_queued')
        self.watch.tick();self.assertEqual(len(self.remote.sessions),2)
        self.assertEqual(self.state['active']['previous']['cwd'],job['cwd'])

    def test_recovery_cannot_close_a_worker_adopted_for_another_turn(self):
        job,_=self.failed_worker();self.remote.sessions[job['session_id']]['open_turn_id']='someone-elses-turn'
        with self.assertRaisesRegex(w.Problem,'other_pending_work'):
            self.watch.recover(42,'Authentication restored','recovery-1')
        self.assertFalse(any(name=='session_close' for name,_ in self.remote.calls))

    def test_recovery_requires_current_work_metadata_and_original_last_turn(self):
        job,_=self.failed_worker();session=self.remote.sessions[job['session_id']]
        session['work']['last_turn']['turn_id']='another-completed-turn'
        with self.assertRaisesRegex(w.Problem,'requires_inspection'):
            self.watch.recover(42,'Authentication restored','recovery-1')
        session.pop('work')
        with self.assertRaisesRegex(w.Problem,'requires_inspection'):
            self.watch.recover(42,'Authentication restored','recovery-1')

    def test_recover_failed_resume_before_the_first_turn(self):
        job,op=self.failed_worker()
        op.update(state='failed',code='resume_failed',turn_id=None)
        session=self.remote.sessions[job['session_id']]
        session.update(lifecycle='failed')
        with self.assertRaisesRegex(w.Problem,'requires_inspection'):
            self.watch.recover(42,'Replace empty worker','recovery-1')
        session['work']['last_turn']=None
        session['work']['queue']['operator']=1
        with self.assertRaisesRegex(w.Problem,'other_pending_work'):
            self.watch.recover(42,'Replace empty worker','recovery-1')
        session['work']['queue']['operator']=0
        with self.assertRaisesRegex(w.Problem,'close_empty_failed_worker_before_recovering'):
            self.watch.recover(42,'Replace empty worker','recovery-1')
        session['lifecycle']='closed'
        self.assertEqual(self.watch.recover(42,'Replace empty worker','recovery-1')['status'],'queued')
        self.assertEqual(self.watch.recover(42,'Replace empty worker','recovery-1')['status'],'already_queued')
        self.assertFalse(any(name=='session_close' for name,_ in self.remote.calls))

    def test_truncated_excerpt_is_reconstructed_with_the_exact_item_version(self):
        self.remote.truncated=True
        self.assertEqual(self.watch.tick(),'worker_finished')
        chunks=[args for name,args in self.remote.calls if name=='session_read' and 'item_id' in args]
        self.assertEqual(chunks[0]['version'],1)
        self.assertEqual(self.state['prs']['42']['report']['status'],'waiting_external')

    def test_snapshot_scope_mismatch_cannot_create_a_session(self):
        self.src.pr['author']='someone-else'
        with self.assertRaisesRegex(w.Problem,'scope_mismatch'):self.watch.tick()
        self.assertFalse(self.remote.sessions)

    def test_reporting_preserves_closed_worker_link_and_omits_prompts(self):
        self.watch.tick();self.watch.publish()
        data=json.loads(Path(self.c['public_status_file']).read_text())
        self.assertEqual(data['prs'][0]['worker_session_id'],'s1')
        self.assertNotIn('commands',json.dumps(data));self.assertNotIn('Scope and authorization',json.dumps(data))

    def test_gateway_failure_during_settlement_keeps_the_same_worker_and_snapshot(self):
        self.remote.running=True
        self.watch.tick()
        self.remote.running=False
        for value in self.remote.ops.values():value['state']='completed'
        self.now+=14
        with mock.patch.object(self.src,'call',side_effect=w.Problem('github_http_502')):
            with self.assertRaisesRegex(w.Problem,'github_http_502'):self.watch.tick()
        self.assertNotIn('error',self.state['active'])
        self.assertEqual(self.state['polled_at'],1000)
        self.watch.publish()
        data=json.loads(Path(self.c['public_status_file']).read_text())
        self.assertEqual(data['last_success_age_seconds'],14)
        self.assertEqual(data['active_job']['session_id'],'s1')
        # Older controllers persisted this source failure against the job.
        self.state['active']['error']='github_http_502'
        self.assertEqual(self.watch.tick(),'worker_finished')
        self.assertEqual(len(self.remote.sessions),1)
        self.assertEqual(self.state['polled_at'],1014)

    def test_failed_initial_read_has_no_age_or_worker(self):
        self.now=0
        with mock.patch.object(self.src,'call',side_effect=w.Problem('github_http_401')):
            with self.assertRaisesRegex(w.Problem,'github_http_401'):self.watch.tick()
        self.watch.publish()
        data=json.loads(Path(self.c['public_status_file']).read_text())
        self.assertIsNone(data['last_success_age_seconds'])
        self.assertEqual(data['prs'],[])
        self.assertFalse(self.remote.sessions)
        self.assertEqual(w.github_read_failure('github_http_401')[0],'github_authentication_required')
        self.assertEqual(w.github_read_failure('github_http_502')[0],'github_unavailable')

    def test_large_valid_state_has_a_separate_budget_from_credentials_and_network(self):
        path=Path(self.tmp.name)/'state.json'
        value={'history':[{'evidence':'x'*(w.runner.MAX_REPLY+1)}]}
        w.save_json(path,value)
        with self.assertRaisesRegex(w.Problem,'invalid_json_file'):w.read_json(path)
        self.assertEqual(w.read_json(path,max_bytes=w.MAX_STATE_BYTES),value)
        self.assertEqual(w.runner.MAX_REPLY,1024*1024)

    def test_operator_decision_resumes_once_and_preserves_receipt_idempotency(self):
        self.watch.tick();self.state['prs']['42']['paused']=True
        result=w.resume(self.state,42,'Use the smaller fix','decision-1')
        self.assertEqual(result['status'],'queued')
        self.assertEqual(w.resume(self.state,42,'Use the smaller fix','decision-1')['status'],'already_queued')
        with self.assertRaisesRegex(w.Problem,'request_key_conflict'):
            w.resume(self.state,42,'Do something different','decision-1')
        self.watch.tick();self.assertEqual(len(self.remote.sessions),2)
        self.assertEqual(self.watch.tick(),'idle')

    def test_operator_resume_cannot_duplicate_an_unsettled_worker(self):
        self.remote.running=True;self.watch.tick()
        with self.assertRaisesRegex(w.Problem,'settle_existing_worker'):
            w.resume(self.state,42,'Continue','decision-1')

    def test_new_comment_during_worker_is_not_consumed_with_old_events(self):
        self.remote.running=True;self.watch.tick()
        self.src.pr['comments']=[{'id':10,'author':'reviewer','body':'New while running','updated_at':'t1'}]
        self.remote.running=False
        for value in self.remote.ops.values():value['state']='completed'
        self.watch.tick();self.assertIsNone(self.state['active'])
        self.watch.tick();self.assertEqual(len(self.remote.sessions),2)

    def test_source_refuses_other_authors_before_thread_fetch(self):
        cfg={'gh':'gh','repo':'example/project','author':'operator','fork':'operator/project'}
        g=source.GitHub(cfg);g.api=mock.Mock(return_value={'user':{'login':'other'},'base':{'repo':{'full_name':'example/project'}}})
        g.threads=mock.Mock()
        with self.assertRaisesRegex(source.SourceError,'outside_configured_pr_scope'):g.pr(42)
        g.threads.assert_not_called()

    def test_github_reads_retry_only_a_bounded_set_of_gateway_failures(self):
        g=source.GitHub({'gh':'gh','repo':'example/project'})
        def result(status):
            return subprocess.CompletedProcess([],1,b'',f'gh: private body (HTTP {status})\n'.encode())

        success=subprocess.CompletedProcess([],0,b'{"items":[]}',b'')
        with mock.patch.object(source.subprocess,'run',side_effect=[result(502),success]) as call, \
                mock.patch.object(source.time,'sleep') as sleep:
            self.assertEqual(g.api('search/issues?q=test'),{'items':[]})
            self.assertEqual(call.call_count,2)
            sleep.assert_called_once_with(1)
        for status, attempts in ((401,1),(403,1),(429,1),(503,3),(504,3)):
            with self.subTest(status=status), \
                    mock.patch.object(source.subprocess,'run',return_value=result(status)) as call, \
                    mock.patch.object(source.time,'sleep'):
                with self.assertRaisesRegex(source.SourceError,f'^github_http_{status}$'):
                    g.threads(42)
                self.assertEqual(call.call_count,attempts)
        with mock.patch.object(source.subprocess,'run',side_effect=subprocess.TimeoutExpired('gh',90)) as call:
            with self.assertRaisesRegex(source.SourceError,'^github_read_timeout$'):
                g.api('user')
            self.assertEqual(call.call_count,1)

    def test_changed_head_before_admission_repolls_without_stranding_the_watcher(self):
        original=self.src.call
        def call(args):
            if args['action']=='prepare' and self.src.pr['head']==A:
                self.src.pr['head']=B
                raise w.Problem('pr_head_changed_repoll')
            return original(args)
        self.src.call=call
        self.assertEqual(self.watch.tick(),'repoll_required')
        self.assertIsNone(self.state['active'])
        self.assertFalse(self.remote.sessions)
        self.now+=1
        self.assertEqual(self.watch.tick(),'worker_finished')
        self.assertEqual(len(self.remote.sessions),1)
        self.assertEqual(self.state['history'][-1]['pr']['head'],B)

    def test_source_snapshot_skips_only_explicitly_out_of_fork_prs(self):
        g=source.GitHub({'gh':'gh','repo':'example/project','author':'operator','fork':'operator/project'})
        g.identity=mock.Mock()
        g.api=mock.Mock(return_value=[{'total_count':2,'incomplete_results':False,'items':[{'number':41},{'number':42}]}])
        g.pr=mock.Mock(side_effect=[source.SourceError('outside_configured_fork'),pr()])
        self.assertEqual(g.snapshot()['prs'],[pr()])
        for error in ('github_http_403','outside_configured_pr_scope'):
            with self.subTest(error=error):
                g.pr=mock.Mock(side_effect=source.SourceError(error))
                with self.assertRaisesRegex(source.SourceError,error):g.snapshot()

    def test_worker_adopted_during_report_read_is_not_closed_or_cleaned(self):
        original=self.remote.call
        def call(name,args):
            if name=='session_read':
                session=next(iter(self.remote.sessions.values()))
                session['open_turn_id']='operator-turn'
                session['work']['current_turn_id']='operator-turn'
            return original(name,args)
        self.remote.call=call
        self.assertEqual(self.watch.tick(),'worker_finished')
        self.assertFalse(any(name=='session_close' for name,_ in self.remote.calls))
        self.assertFalse(any(args['action']=='cleanup' for args in self.src.calls))
        self.assertTrue(self.state['history'][-1]['adopted'])

    def test_visible_queued_work_prevents_completed_worker_closure(self):
        original=self.remote.call
        def call(name,args):
            if name=='session_get':
                self.remote.sessions[args['session_id']]['work']['queue']['operator']=1
            return original(name,args)
        self.remote.call=call
        self.assertEqual(self.watch.tick(),'worker_finished')
        self.assertFalse(any(name=='session_close' for name,_ in self.remote.calls))
        self.assertTrue(self.state['history'][-1]['adopted'])

    def test_incomplete_current_work_metadata_cannot_authorize_closure(self):
        original=self.remote.call
        def call(name,args):
            result=original(name,args)
            if name=='session_get':result['session'].pop('work')
            return result
        self.remote.call=call
        self.assertEqual(self.watch.tick(),'worker_finished')
        self.assertFalse(any(name=='session_close' for name,_ in self.remote.calls))
        self.assertFalse(any(args['action']=='cleanup' for args in self.src.calls))

    def test_a_later_completed_turn_prevents_worker_closure(self):
        original=self.remote.call
        def call(name,args):
            if name=='session_read':
                session=next(iter(self.remote.sessions.values()))
                session['work']['last_turn']={'turn_id':'later-operator-turn'}
            return original(name,args)
        self.remote.call=call
        self.assertEqual(self.watch.tick(),'worker_finished')
        self.assertFalse(any(name=='session_close' for name,_ in self.remote.calls))
        self.assertFalse(any(args['action']=='cleanup' for args in self.src.calls))

    def test_revoked_scope_after_preparation_cannot_send_the_first_brief(self):
        self.remote.lost='session_create'
        with self.assertRaisesRegex(w.Problem,'network_result_unknown'):self.watch.tick()
        self.c['assistant']['workers']=[]
        self.assertEqual(self.watch.tick(),'needs_operator')
        self.assertFalse(any(name=='session_prompt' for name,_ in self.remote.calls))

    def test_full_inbox_defers_notification_without_stranding_a_completed_job(self):
        with mock.patch.object(self.inbox,'enqueue',side_effect=w.Problem('assistant_inbox_full')):
            self.assertEqual(self.watch.tick(),'worker_finished')
        self.assertIsNone(self.state['active'])
        self.assertEqual(self.watch.tick(),'idle')
        self.assertEqual(len(self.remote.sessions),1)
        self.assertTrue(any('"report"' in text for text,kind in self.inbox.rows.values()))

    def test_oversized_write_preserves_the_last_readable_ledger(self):
        path=Path(self.tmp.name)/'state.json'
        self.watch.save=lambda value:w.save_json(path,value)
        with mock.patch.object(w,'MAX_STATE_BYTES',1024):
            self.watch.persist()
            before=path.read_bytes()
            self.state['history']=[{'evidence':'x'*2048}]
            with self.assertRaisesRegex(w.Problem,'watcher_state_limit_reached'):self.watch.persist()
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(w.read_json(path,max_bytes=1024)['history'],[])

    def test_notification_restart_uses_the_published_assistant_store_idempotently(self):
        inbox=w.assistant.Store(Path(self.tmp.name)/'assistant')
        for index in range(100):inbox.enqueue('existing:'+str(index),'Existing automation','watch')
        self.watch.inbox=inbox
        self.assertEqual(self.watch.tick(),'worker_finished')
        durable=copy.deepcopy(self.state)
        self.assertEqual(len(durable['notifications']),1)
        with inbox.db(True) as db:db.execute("UPDATE inbox SET state='completed' WHERE request_key='existing:0'")
        for _ in range(2):
            restarted=w.Watch(self.c,copy.deepcopy(durable),self.src,self.remote,inbox,lambda _:None,lambda:self.now)
            self.assertEqual(restarted.tick(),'idle')
        with inbox.db() as db:
            result=db.execute("SELECT kind,body FROM inbox WHERE request_key LIKE 'pr:%'").fetchall()
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['kind'],'watch')
        self.assertIn('"report"',result[0]['body'])
        self.assertEqual(len(self.remote.sessions),1)

    def test_configuration_requires_boolean_approval_and_enabled_flags(self):
        path=Path(self.tmp.name)/'config.json'
        config=dict(self.c,state_dir=self.tmp.name,assistant_config=str(Path(self.tmp.name)/'assistant.json'),
            operator_approved_push_and_replies=True,allow_merge=False)
        w.save_json(path,config)
        self.assertTrue(w.load_config(path)['operator_approved_push_and_replies'])
        for value in ('false','true',0,1,{},[]):
            with self.subTest(approval=value):
                w.save_json(path,dict(config,operator_approved_push_and_replies=value))
                with self.assertRaises(w.Problem):w.load_config(path)
        w.save_json(path,dict(config,enabled='false'))
        with self.assertRaises(w.Problem):w.load_config(path)

    def test_source_normalizes_rest_check_case(self):
        cfg={'gh':'gh','repo':'example/project','author':'operator','fork':'operator/project'}
        g=source.GitHub(cfg)
        g.api=mock.Mock(return_value={'user':{'login':'operator'},'base':{'repo':{'full_name':'example/project'},'ref':'main','sha':B},
            'head':{'repo':{'full_name':'operator/project'},'sha':A,'ref':'fix/test'},'title':'Fix','html_url':'https://example/pr/42',
            'state':'open','draft':False,'mergeable':True,'mergeable_state':'clean','labels':[],'assignees':[]})
        g.threads=mock.Mock(return_value=([],None))
        rows = {
            'check_runs':[{'id':1,'name':'test','status':'completed','conclusion':'failure',
                           'check_suite':{'id':100}}],
            'workflow_runs':[{'check_suite_id':100,'status':'completed','conclusion':'action_required'}],
        }
        g.rows=mock.Mock(side_effect=lambda path,field=None: rows.get(field, []))
        result=g.pr(42)
        self.assertEqual(result['checks'][0]['status'],'COMPLETED')
        self.assertEqual(result['checks'][0]['conclusion'],'FAILURE')
        self.assertEqual(result['checks'][0]['check_suite_id'], result['runs'][0]['check_suite_id'])
        self.assertTrue(any(key.startswith('check:') for key in policy.events(result,'operator')))


if __name__=='__main__':unittest.main()
