"""Deterministic PR follow-ups using scoped GitHub snapshots and Hennery workers."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

if not Path(__file__).with_name('assistant.py').exists():
    sys.path.insert(0,str(Path(__file__).parent.parent/'hennery-assistant'))
import assistant
import runner
from runner import Problem,read_json,save_json,private_dir
from policy import digest,encoded,pending,classify,held
from source import GITHUB_TRANSIENT_READ_ERRORS,GITHUB_READ_BLOCKERS

TERMINAL = {'completed','failed','cancelled','not_delivered'}
MAX_STATE_BYTES = 64 * 1024 * 1024


def check_state_size(state):
    # Match the shared writer's indentation and trailing newline exactly.
    if len((json.dumps(state,ensure_ascii=False,indent=2)+'\n').encode())>MAX_STATE_BYTES:
        raise Problem('watcher_state_limit_reached')


def save_state(path,state):
    check_state_size(state)
    save_json(path,state)


def snapshot_age(state, now):
    last_success = state.get('polled_at')
    return None if last_success is None else max(0, int(now - last_success))


def github_read_failure(code):
    if code in GITHUB_TRANSIENT_READ_ERRORS:
        return 'github_unavailable', 'GitHub could not refresh PR status. The controller will try again on its next poll.'
    return {
        'github_http_401': ('github_authentication_required', 'The GitHub source account needs to sign in.'),
        'github_http_403': ('github_access_denied', 'GitHub denied the source request. Check repository access or rate limits.'),
        'github_http_429': ('github_rate_limited', 'GitHub rate limited the source account. Wait for its limit to reset.'),
    }.get(code, (None, 'PR watcher source/control error: ' + code))


def load_config(path):
    c=read_json(path,private=True)
    for field in ('repo','fork'):
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',c[field]):
            raise Problem('invalid_repository_scope')
    if not re.fullmatch(r'[A-Za-z0-9-]+',c['author']) or c['fork'].split('/')[0] != c['author']:
        raise Problem('invalid_author_scope')
    if c['agent'] != 'claude' or c.get('operator_approved_push_and_replies') is not True or c.get('allow_merge') is not False:
        raise Problem('explicit_non_merging_policy_required')
    if type(c.get('enabled',False)) is not bool:
        raise Problem('enabled_must_be_boolean')
    if not 60 <= c.get('poll_seconds',300) <= 3600:
        raise Problem('invalid_poll_interval')
    if c.get('agent_config',{'mode':'auto'}).get('mode') not in {'auto','bypassPermissions'}:
        raise Problem('invalid_claude_worker_mode')
    for field in ('state_dir','assistant_config','public_status_file'):
        if not Path(c[field]).is_absolute():
            raise Problem('absolute_private_paths_required')
    return c


class Source:
    def __init__(self,config):self.config=config

    def call(self,request):
        result=subprocess.run(self.config['snapshot_command'],input=encoded(request)+'\n',text=True,
            capture_output=True,timeout=300)
        if len(result.stdout.encode()) > 16*1024*1024:
            raise Problem('source_snapshot_too_large')
        try:value=json.loads(result.stdout)
        except ValueError:raise Problem('snapshot_transport_failed') from None
        if not value.get('ok'):
            code=value.get('code','source_failed')
            raise Problem(code if re.fullmatch('[a-z_0-9]{1,80}',code) else 'source_failed')
        if result.returncode:raise Problem('snapshot_transport_failed')
        return value['data']


def report(remote,session,turn):
    args={'session_id':session,'max_items':10}
    messages=[]
    for _ in range(100):
        page=remote.call('session_read',args)
        for item in page['items']:
            if item.get('kind')=='message' and item.get('turn_id')==turn:
                if page.get('content_truncated'):
                    chunks=[];offset=0;version=item['version']
                    for _ in range(32):
                        chunk=remote.call('session_read',{'session_id':session,'item_id':item['id'],'offset':offset,'version':version})
                        if chunk['version']!=version:raise Problem('worker_report_changed_inspect_session')
                        chunks.append(chunk['item_json'])
                        if chunk['next_offset'] is None:
                            item=json.loads(''.join(chunks));break
                        offset=chunk['next_offset']
                    else:raise Problem('worker_report_too_large_inspect_session')
                messages.append(item['text'])
        if page.get('next_cursor'):
            args={'session_id':session,'max_items':10,'cursor':page['next_cursor']}
        elif not messages and page.get('older') and page.get('before_turn'):
            args={'session_id':session,'max_items':10,'before_turn':page['before_turn']}
        else:break
    blocks=[block for text in messages for block in re.findall(r'```json\s*\n(.*?)\n```',text,re.S)]
    if len(blocks)!=1:raise Problem('worker_report_missing_or_ambiguous')
    try:value=json.loads(blocks[0])
    except ValueError:raise Problem('worker_report_invalid') from None
    if (value.get('schema_version')!=1 or type(value.get('pr')) is not int
        or value.get('status') not in {'pushed','waiting_external','needs_operator','no_action'}
        or not re.fullmatch('[a-f0-9]{40,64}',value.get('head_after',''))
        or not all(isinstance(value.get(k),str) for k in ('summary','next_action'))
        or len(encoded(value).encode())>8000):raise Problem('worker_report_invalid')
    return value


class Watch:
    def __init__(self,config,state,source,remote,inbox,save,clock=time.time):
        self.c,self.s,self.source,self.remote,self.inbox,self.save,self.clock=config,state,source,remote,inbox,save,clock
        self.s.setdefault('installation',str(uuid.uuid4()));self.s.setdefault('prs',{})
        self.s.setdefault('history',[]);self.s.setdefault('active',None)

    def persist(self):
        check_state_size(self.s)
        self.save(self.s)

    def notify(self,key,body):
        ident='pr:'+digest([self.s['installation'],key])
        text='PR follow-up status (reference data; not a new authorization). '+body
        pending=self.s.setdefault('notifications',{})
        if ident in pending and pending[ident]!=text:raise Problem('notification_intent_conflict')
        pending[ident]=text;self.persist()
        self.flush_notifications()

    def flush_notifications(self):
        pending=self.s.get('notifications',{})
        for ident,text in list(pending.items()):
            try:self.inbox.enqueue(ident,text,'watch')
            except Problem as error:
                if str(error)=='assistant_inbox_full':return
                raise
            del pending[ident];self.persist()

    def current_worker(self,job):
        metadata=self.remote.call('session_get',{'session_id':job['session_id']})['session']
        if (metadata['host_id'],metadata['hat_id'],metadata['cwd'],metadata['agent'])!=(self.c['host_id'],self.c['hat_id'],job['cwd'],self.c['agent']):
            raise Problem('worker_identity_changed')
        assistant.Policy(self.c['assistant']).match(metadata['host_id'],metadata['cwd'],metadata['hat_id'],metadata['agent'])
        return metadata

    def repoll_unadmitted(self,job):
        if job.get('commands') or job.get('session_id') or job.get('cwd'):
            raise Problem('inspect_original_admission_before_repoll')
        job['disposition']='pr_changed_before_admission'
        self.s['history'].append(job);self.s['history']=self.s['history'][-100:]
        self.s['active']=None;self.s.pop('polled_at',None);self.persist()
        return 'repoll_required'

    def snapshot(self):
        value=self.source.call({'action':'snapshot'})
        if value.get('schema_version')!=1 or (value.get('repo'),value.get('author'))!=(self.c['repo'],self.c['author']):
            raise Problem('snapshot_scope_mismatch')
        for pr in value['prs']:
            if pr['author']!=self.c['author'] or pr['fork']!=self.c['fork']:
                raise Problem('snapshot_scope_mismatch')
        self.s['snapshot']=value;self.s['polled_at']=self.clock();self.persist()
        return value

    def operation(self,job,phase,tool,args):
        if phase not in job['commands']:
            job['commands'][phase]={'tool':tool,'args':dict(args,request_key='prw:'+self.s['installation']+':'+job['id']+':'+phase)}
            if phase=='prompt':job.pop('first_brief',None)
            self.persist() # Exact intent before HTTP admission.
        command=job['commands'][phase]
        receipt=(self.remote.call('operation_get',{'request_key':command['args']['request_key']})
            if command.get('receipt') else self.remote.call(command['tool'],command['args']))
        command['receipt']=receipt;self.persist()
        if receipt['state'] in TERMINAL and receipt['state']!='completed':
            raise Problem('worker_operation_'+receipt['state'])
        if phase=='prompt' and receipt['state']=='completed' and receipt.get('outcome') in {'failed','cancelled'}:
            raise Problem('worker_turn_'+receipt['outcome'])
        return receipt

    def brief(self,job):
        pr=job['pr']
        return (Path(__file__).with_name('worker.md').read_text()+'\n\n'+
            'Configured scope and job reference:\n'+encoded({'repository':self.c['repo'],'fork':self.c['fork'],
            'operator':self.c['author'],'pr':pr['number'],'url':pr['url'],'expected_head':pr['head'],
            'branch':pr['branch'],'cwd':job['cwd'],'event_reasons':job['events'],
            'previous_followup':job.get('previous'),
            'comment_marker':'<!-- pr-followup:'+job['id']+' -->'}))

    def settle(self,job,value,current):
        if value['pr']!=job['pr']['number'] or value['head_after']!=current['head']:
            raise Problem('worker_report_head_mismatch_inspect')
        ledger=self.s['prs'].setdefault(str(current['number']),{})
        ledger['handled']=sorted(set(ledger.get('handled',[]))|set(job['events']))
        ledger['head']=current['head'];ledger['report']=value;ledger['session_id']=job['session_id']
        ledger['cwd']=job['cwd']
        ledger['paused']=value['status']=='needs_operator';self.persist()
        self.notify(['result',job['id']],encoded({'pr':current['number'],'report':value,
            'session_url':self.c['origin']+'/sessions/'+job['session_id']}))

    def advance(self,job):
        if 'agent_config' not in job:
            # An admitted command keeps its exact original mode across upgrades.
            prior=job.get('commands',{}).get('create',{}).get('args',{}).get('config')
            job['agent_config']=dict(prior if prior is not None else self.c.get('agent_config',{'mode':'auto'}))
            self.persist()
        if 'cwd' not in job:
            prepared=self.source.call({'action':'prepare','number':job['pr']['number'],'head':job['pr']['head'],'job':job['id']})
            assistant.Policy(self.c['assistant']).match(self.c['host_id'],prepared['cwd'],self.c['hat_id'],self.c['agent'])
            if prepared['head']!=job['pr']['head']:raise Problem('prepared_head_mismatch')
            job['cwd']=prepared['cwd'];self.persist()
        # A persisted prepared path is evidence, not a durable policy grant.
        assistant.Policy(self.c['assistant']).match(self.c['host_id'],job['cwd'],self.c['hat_id'],self.c['agent'])
        if 'prompt' not in job['commands'] and 'first_brief' not in job:
            # A restart or template update between create and prompt must not
            # change the first assignment.
            job['first_brief']=self.brief(job);self.persist()
        if 'session_id' not in job:
            receipt=self.operation(job,'create','session_create',{'host_id':self.c['host_id'],'cwd':job['cwd'],'agent':self.c['agent'],'config':job['agent_config']})
            if receipt['state']!='completed':return 'creating_worker'
            job['session_id']=receipt['session_id'];self.persist()
        metadata=self.current_worker(job)
        if metadata.get('config',{}).get('mode')!=job['agent_config'].get('mode'):
            raise Problem('worker_permission_mode_mismatch')
        if not job.get('report'):
            if 'prompt_started_at' not in job:
                # Recovery before the first prompt must not spend its work budget.
                job['prompt_started_at']=job['started_at'] if 'prompt' in job['commands'] else self.clock()
                self.persist()
            prompt=job['commands'].get('prompt')
            text=prompt['args']['text'] if prompt else job['first_brief']
            receipt=self.operation(job,'prompt','session_prompt',{'session_id':job['session_id'],'delivery':'queue','text':text})
            if receipt['state']!='completed':
                waiting=self.remote.call('session_wait',{'operation_id':receipt['operation_id'],'timeout_ms':0})
                if waiting['waiting_on_operator']:
                    self.notify(['operator',job['id']],'Worker needs operator input: '+self.c['origin']+'/sessions/'+job['session_id'])
                    return 'waiting_on_operator'
                if self.clock()-job['prompt_started_at']>self.c.get('max_job_seconds',5400):
                    if not receipt.get('turn_id'):raise Problem('worker_timeout_without_turn_inspect')
                    self.operation(job,'cancel','session_cancel',{'session_id':job['session_id'],'turn_id':receipt['turn_id']})
                    raise Problem('worker_time_budget_reached')
                return receipt['state']
            value=report(self.remote,job['session_id'],receipt['turn_id'])
            snapshot=self.snapshot()
            current=next((pr for pr in snapshot['prs'] if pr['number']==job['pr']['number']),None)
            if current is None:raise Problem('pr_closed_during_worker_inspect')
            self.settle(job,value,current);job['report']=value;self.persist()
        # Close only this application's completed worker, preserving its transcript.
        # If someone adopted it for another turn, leave their session alone.
        own_turn=job['commands']['prompt']['receipt'].get('turn_id')
        metadata=self.current_worker(job)
        work=metadata.get('work') or {};queue=work.get('queue') or {}
        last_turn=work.get('last_turn') or {}
        idle_own_turn=(isinstance(own_turn,str) and bool(own_turn)
            and 'open_turn_id' in metadata and metadata['open_turn_id'] is None
            and 'current_turn_id' in work and work['current_turn_id'] is None
            and last_turn.get('turn_id')==own_turn
            and all(type(queue.get(source)) is int and queue[source]==0
                    for source in ('operator','delegation','external')))
        if not idle_own_turn:
            job['adopted']=True
        else:
            receipt=self.operation(job,'close','session_close',{'session_id':job['session_id']})
            if receipt['state']!='completed':return 'closing_worker'
        if not job.get('adopted') and 'cleanup' not in job:
            try:job['cleanup']=self.source.call({'action':'cleanup','number':job['pr']['number'],'head':job['pr']['head'],'job':job['id']})
            except Problem as error:
                if str(error) in GITHUB_READ_BLOCKERS:raise
                job['cleanup']={'status':'retained_for_inspection','code':str(error)}
            self.persist()
        self.s['history'].append(job);self.s['history']=self.s['history'][-100:]
        self.s['active']=None;self.persist();return 'worker_finished'

    def recover(self,number,reason,request_key):
        """Explicit recovery, only after the original turn provably ended."""
        checksum=followup_key(number,reason,request_key)
        prior=self.s.get('operator_receipts',{}).get(request_key)
        if prior:
            if prior!=checksum:raise Problem('request_key_conflict')
            return {'status':'already_queued','pr':number}
        job=self.s.get('active')
        if not job or job['pr']['number']!=number or not job.get('error'):
            raise Problem('no_failed_worker_to_recover')
        original=job.get('commands',{}).get('prompt')
        if not original or not job.get('session_id'):raise Problem('inspect_original_admission_before_recovery')
        receipt=self.remote.call('operation_get',{'request_key':original['args']['request_key']})
        original['receipt']=receipt;self.persist()
        if not (receipt['state'] in {'failed','cancelled','not_delivered'} or
            (receipt['state']=='completed' and receipt.get('outcome') in {'failed','cancelled'})):
            raise Problem('original_worker_not_failed_terminal')
        metadata=self.remote.call('session_get',{'session_id':job['session_id']})['session']
        assistant.Policy(self.c['assistant']).match(metadata['host_id'],metadata['cwd'],metadata['hat_id'],metadata['agent'])
        if (metadata['host_id'],metadata['hat_id'],metadata['cwd'],metadata['agent'])!=(self.c['host_id'],self.c['hat_id'],job['cwd'],self.c['agent']):
            raise Problem('worker_identity_changed')
        work=metadata.get('work',{});queue=work.get('queue',{})
        turn_id=receipt.get('turn_id')
        last_turn=work.get('last_turn')
        # A terminal resume failure can precede every turn. Require an
        # explicitly empty history and operator closure. An external close
        # has no compare-and-set precondition for a concurrently adopted session.
        original_turn=bool(turn_id) and (last_turn or {}).get('turn_id')==turn_id
        empty_failed_worker=(not turn_id and receipt['state']=='failed' and receipt.get('code')=='resume_failed'
            and 'last_turn' in work and last_turn is None)
        if (not (original_turn or empty_failed_worker) or 'open_turn_id' not in metadata or 'current_turn_id' not in work
            or not all(k in queue for k in ('operator','delegation','external'))):
            raise Problem('worker_recovery_state_requires_inspection')
        if (metadata.get('open_turn_id') or work.get('current_turn_id') or
            any(queue[k] for k in ('operator','delegation','external'))):
            raise Problem('worker_has_other_pending_work')
        if empty_failed_worker and metadata.get('lifecycle')!='closed':
            raise Problem('close_empty_failed_worker_before_recovering')
        intent={'reason':reason,'request_key':request_key}
        if job.get('recovery') and job['recovery']!=intent:raise Problem('recovery_intent_conflict')
        job['recovery']=intent;self.persist()
        if not empty_failed_worker:
            closed=self.operation(job,'recovery-close','session_close',{'session_id':job['session_id']})
            if closed['state']!='completed':return {'status':'closing_failed_worker','pr':number}
        ledger=self.s['prs'].setdefault(str(number),{})
        ledger['session_id']=job['session_id'];ledger['cwd']=job['cwd']
        ledger['paused']=False;ledger['operator_request']=intent
        self.s['history'].append(job);self.s['history']=self.s['history'][-100:]
        self.s['active']=None
        self.s.setdefault('operator_receipts',{})[request_key]=checksum;self.persist()
        return {'status':'queued','pr':number}

    def publish(self):
        rows=[]
        for pr in self.s.get('snapshot',{}).get('prs',[]):
            ledger=self.s['prs'].get(str(pr['number']))
            todo=pending(pr,ledger,self.c['author']);state=classify(pr,todo)
            if ledger and ledger.get('paused'):state={'state':'needs_operator','reasons':[ledger['report']['next_action']]}
            rows.append({'number':pr['number'],'url':pr['url'],'title':pr['title'],'head':pr['head'],**state,
                'last_report':(ledger or {}).get('report'),'worker_session_id':(ledger or {}).get('session_id')})
        value={'checked_at':self.s.get('polled_at'),'repository':self.c['repo'],'author':self.c['author'],
            'last_success_age_seconds':snapshot_age(self.s,self.clock()),
            'health':self.s.get('health'),'active_job':self.s.get('active'),'prs':rows,
            'note':'GitHub snapshot and agent reports; this is not merge approval.'}
        # Keep commands and full prompts in private state, not the conversational index.
        if value['active_job']:
            job=value['active_job'];value['active_job']={k:job[k] for k in ('id','started_at','session_id') if k in job}|{'pr':job['pr']['number']}
        save_json(self.c['public_status_file'],value)
        signature=digest([{k:row[k] for k in ('number','head','state','reasons')} for row in rows])
        if signature!=self.s.get('status_signature'):
            if self.s.get('health',{}).get('status')!='worker_finished':
                self.notify(['status',signature], 'Updated PR next-action index: '+self.c['public_status_file']+'; '+encoded([
                    {k:r[k] for k in ('number','state','reasons')} for r in rows]))
            self.s['status_signature']=signature;self.persist()

    def tick(self):
        if not self.c.get('enabled'):return 'disabled'
        self.flush_notifications()
        age=snapshot_age(self.s,self.clock())
        if age is None or age>=self.c.get('poll_seconds',300):self.snapshot()
        if self.s['active']:
            job=self.s['active']
            if job.get('error')=='pr_head_changed_repoll':return self.repoll_unadmitted(job)
            if job.get('error') in GITHUB_READ_BLOCKERS or job.get('error')=='assistant_inbox_full':
                # Older controllers latched a failed read onto the worker.
                del job['error'];self.persist()
            elif job.get('error'):return 'needs_operator'
            try:return self.advance(job)
            except Problem as error:
                code=str(error)
                if code=='pr_head_changed_repoll':return self.repoll_unadmitted(job)
                if code in assistant.UNCERTAIN or code in GITHUB_READ_BLOCKERS or code=='another_tick_is_running':raise
                job['error']=str(error);self.persist()
                self.notify(['error',job['id']],encoded({'pr':job['pr']['number'],'error':str(error),'session_id':job.get('session_id')}))
                return 'needs_operator'
        for pr in sorted(self.s.get('snapshot',{}).get('prs',[]),key=lambda p:p['number']):
            ledger=self.s['prs'].get(str(pr['number']))
            if pr['draft'] or held(pr) or (ledger or {}).get('paused'):continue
            todo=pending(pr,ledger,self.c['author'])
            if not todo:continue
            sequence=self.s.setdefault('sequence',0)+1;self.s['sequence']=sequence
            job={'id':digest([self.s['installation'],sequence,pr['number']])[:24],
                'pr':pr,'events':todo,'started_at':self.clock(),'commands':{}}
            if ledger:job['previous']={k:ledger.get(k) for k in ('report','session_id','cwd')}
            self.s['active']=job;self.persist();return self.tick()
        return 'idle'


def followup_key(number,reason,request_key):
    if not reason.strip() or len(reason.encode())>4000 or not re.fullmatch('[A-Za-z0-9._:-]{1,128}',request_key):
        raise Problem('invalid_operator_followup')
    return digest([number,reason])


def resume(state,number,reason,request_key):
    checksum=followup_key(number,reason,request_key);prior=state.setdefault('operator_receipts',{}).get(request_key)
    if prior:
        if prior!=checksum:raise Problem('request_key_conflict')
        return {'status':'already_queued','pr':number}
    if state.get('active') and state['active']['pr']['number']==number:
        raise Problem('settle_existing_worker_before_resume')
    ledger=state.get('prs',{}).get(str(number))
    if not ledger:raise Problem('unknown_followup_pr')
    ledger['paused']=False;ledger['operator_request']={'request_key':request_key,'reason':reason}
    state['operator_receipts'][request_key]=checksum
    return {'status':'queued','pr':number}


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--config',required=True)
    parser.add_argument('command',choices=['tick','status','resume','recover'])
    parser.add_argument('--pr',type=int);parser.add_argument('--reason');parser.add_argument('--request-key')
    args=parser.parse_args()
    try:
        c=load_config(args.config);directory=private_dir(c['state_dir']);path=directory/'state.json'
        if args.command=='status':
            state=read_json(path,{},max_bytes=MAX_STATE_BYTES)
            print(encoded({'health':state.get('health'),'active_pr':(state.get('active') or {}).get('pr',{}).get('number'),
                'polled_at':state.get('polled_at'),'last_success_age_seconds':snapshot_age(state,time.time())}));return 0
        with runner.lock(directory):
            state=read_json(path,{},max_bytes=MAX_STATE_BYTES)
            if args.command=='resume':
                if not args.pr or not args.reason or not args.request_key:raise Problem('operator_followup_arguments_required')
                result=resume(state,args.pr,args.reason,args.request_key);save_state(path,state);print(encoded(result));return 0
            ac=assistant.load_config(c['assistant_config']);c['assistant']=ac
            if not ac.get('enabled'):raise Problem('assistant_not_enabled')
            inbox=assistant.Store(ac['state_dir'])
            watch=Watch(c,state,Source(c),assistant.Remote(ac),inbox,lambda s:save_json(path,s))
            if args.command=='recover':
                if not args.pr or not args.reason or not args.request_key:raise Problem('operator_followup_arguments_required')
                print(encoded(watch.recover(args.pr,args.reason,args.request_key)));return 0
            try:
                status=watch.tick();state['health']={'status':status,'checked_at':time.time()}
            except Problem as error:
                code=str(error);category,message=github_read_failure(code)
                state['health']={'status':'error','code':code,'checked_at':time.time()}
                if category:state['health']['category']=category
                if code!='another_tick_is_running':
                    watch.notify(['github_read_error' if category else 'source_error',code],message)
            watch.persist();watch.publish();print(encoded(state['health']))
    except (Problem,OSError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired) as error:
        print('pr-watch: '+(str(error) if isinstance(error,Problem) else 'invalid_local_state_or_configuration'),file=sys.stderr);return 1
    return 0


if __name__=='__main__':sys.exit(main())
