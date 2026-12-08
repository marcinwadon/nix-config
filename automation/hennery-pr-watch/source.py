"""Scoped GitHub snapshot and isolated checkout preparation. No GitHub writes."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

THREADS = '''query($owner:String!,$repo:String!,$number:Int!,$after:String){repository(owner:$owner,name:$repo){pullRequest(number:$number){reviewDecision reviewThreads(first:100,after:$after){nodes{id isResolved isOutdated comments(first:1){nodes{id}}} pageInfo{hasNextPage endCursor}}}}}'''


class SourceError(Exception):
    pass


GATEWAY_CODES = frozenset({'github_http_502', 'github_http_503', 'github_http_504'})
GITHUB_TRANSIENT_READ_ERRORS = GATEWAY_CODES | {'github_read_timeout'}
GITHUB_READ_BLOCKERS = GITHUB_TRANSIENT_READ_ERRORS | {'github_http_401', 'github_http_403', 'github_http_429'}


def command(args, cwd=None, timeout=90):
    result = subprocess.run(args, cwd=cwd, capture_output=True, timeout=timeout,
        env={**os.environ, 'GH_HOST':'github.com', 'GH_PROMPT_DISABLED':'1', 'GIT_TERMINAL_PROMPT':'0'})
    if result.returncode:
        match = re.search(rb'^gh: [^\n]*\(HTTP ([1-5][0-9]{2})\)\s*\Z', result.stderr, re.MULTILINE)
        raise SourceError('github_http_'+match[1].decode() if match else 'source_command_failed')
    if len(result.stdout) > 16 * 1024 * 1024:
        raise SourceError('source_response_too_large')
    return result.stdout.decode()


class GitHub:
    def __init__(self, config):
        self.config = config

    def read(self, args):
        deadline = time.monotonic() + 90
        for delay in (1, 2, None):
            try:
                return json.loads(command(args, timeout=max(0.001, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                raise SourceError('github_read_timeout') from None
            except SourceError as error:
                if str(error) not in GATEWAY_CODES or delay is None or time.monotonic() + delay >= deadline:
                    raise
                time.sleep(delay)

    def api(self, path, pages=False):
        args = [self.config['gh'], 'api', '--hostname', 'github.com', '--method', 'GET']
        if pages:
            args += ['--paginate', '--slurp']
        return self.read(args+[path])

    def rows(self, path, field=None):
        pages = self.api(path, True)
        return [row for page in pages for row in (page[field] if field else page)]

    def identity(self):
        if self.api('user')['login'] != self.config['author']:
            raise SourceError('wrong_github_identity')

    def threads(self, number):
        owner, repo = self.config['repo'].split('/')
        rows, after = [], None
        for _ in range(100):
            args = [self.config['gh'],'api','--hostname','github.com','graphql',
                '-f','query='+THREADS,'-f','owner='+owner,'-f','repo='+repo,'-F','number='+str(number)]
            if after:
                args += ['-f','after='+after]
            # THREADS is a read-only GraphQL query. No mutation uses read().
            result = self.read(args)
            if result.get('errors'):
                raise SourceError('github_graphql_error')
            pr = result['data']['repository']['pullRequest']
            page = pr['reviewThreads']; rows += page['nodes']
            if not page['pageInfo']['hasNextPage']:
                return rows, pr['reviewDecision']
            after = page['pageInfo']['endCursor']
        raise SourceError('thread_pagination_limit')

    def pr(self, number):
        base = 'repos/'+self.config['repo']
        pr = self.api(base+'/pulls/'+str(number))
        if pr['user']['login'] != self.config['author'] or pr['base']['repo']['full_name'] != self.config['repo']:
            raise SourceError('outside_configured_pr_scope')
        if not pr.get('head',{}).get('repo') or pr['head']['repo']['full_name'] != self.config['fork']:
            raise SourceError('outside_configured_fork')
        sha = pr['head']['sha']
        if not re.fullmatch('[a-f0-9]{40,64}',sha):
            raise SourceError('invalid_head_sha')
        threads, decision = self.threads(number)
        def comments(path):
            return [{k:r.get(k) for k in ('id','node_id','body','created_at','updated_at','submitted_at','state','html_url','in_reply_to_id','commit_id','original_commit_id','path','line')}
                | {'author':r.get('user',{}).get('login')} for r in self.rows(path+'?per_page=100')]
        checks = self.rows(base+'/commits/'+sha+'/check-runs?filter=latest&per_page=100','check_runs')
        for check in checks:
            check['status']=(check.get('status') or '').upper()
            check['conclusion']=(check.get('conclusion') or '').upper() or None
        statuses = self.rows(base+'/commits/'+sha+'/statuses?per_page=100')
        runs = self.rows(base+'/actions/runs?head_sha='+sha+'&per_page=100','workflow_runs')
        return {'number':number,'title':pr['title'],'url':pr['html_url'],'state':pr['state'],'draft':pr['draft'],
            'author':pr['user']['login'],'head':sha,'branch':pr['head']['ref'],'fork':pr['head']['repo']['full_name'],
            'base_ref':pr['base']['ref'],'base_sha':pr['base']['sha'],'mergeable':pr['mergeable'],
            'merge_state':pr.get('mergeable_state'),'review_decision':decision,
            'labels':[r['name'] for r in pr['labels']], 'assignees':[r['login'] for r in pr['assignees']],
            'comments':comments(base+'/issues/'+str(number)+'/comments'),
            'reviews':comments(base+'/pulls/'+str(number)+'/reviews'),
            'review_comments':comments(base+'/pulls/'+str(number)+'/comments'),'threads':threads,
            'checks':[{k:r.get(k) for k in ('id','name','status','conclusion','completed_at','details_url')}
                | {'check_suite_id':(r.get('check_suite') or {}).get('id')} for r in checks],
            'statuses':[{k:r.get(k) for k in ('id','context','state','updated_at','target_url')} for r in statuses],
            'runs':[{k:r.get(k) for k in ('id','status','conclusion','updated_at','html_url','check_suite_id')} for r in runs]}

    def snapshot(self):
        self.identity()
        query = 'repo:'+self.config['repo']+' is:pr is:open author:'+self.config['author']
        import urllib.parse
        pages = self.api('search/issues?q='+urllib.parse.quote(query)+'&per_page=100',True)
        if any(p.get('incomplete_results') for p in pages):
            raise SourceError('incomplete_pr_search')
        rows = [r for p in pages for r in p['items']]
        if len(rows) != pages[0]['total_count']:
            raise SourceError('incomplete_pr_search')
        scoped=[]
        for row in rows:
            try:scoped.append(self.pr(row['number']))
            except SourceError as error:
                if str(error)!='outside_configured_fork':raise
        return {'schema_version':1,'repo':self.config['repo'],'author':self.config['author'],
            'prs':scoped}

    def prepare(self, request):
        if set(request) != {'action','number','head','job'} or not re.fullmatch('[a-f0-9]{24}',request['job']):
            raise SourceError('invalid_prepare_request')
        self.identity()
        # Re-read the canonical head before touching local Git state.
        pr = self.pr(request['number'])
        if pr['state'] != 'open' or pr['draft'] or pr['head'] != request['head']:
            raise SourceError('pr_head_changed_repoll')
        git, repo = self.config['git'], self.config['checkout']
        directory = Path(self.config['worktree_root'])/('pr-'+str(pr['number'])+'-'+request['job'])
        marker = directory.parent/(directory.name+'.json')
        expected = {'head':pr['head'],'job':request['job'],'cwd':str(directory)}
        if directory.exists():
            if not marker.is_file() or json.loads(marker.read_text()) != expected:
                raise SourceError('worktree_requires_inspection')
            return expected
        directory.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        command([git,'-C',repo,'fetch','--no-tags','https://github.com/'+self.config['fork']+'.git',pr['head']])
        command([git,'-C',repo,'worktree','add','--detach',str(directory),pr['head']])
        marker.write_text(json.dumps(expected));marker.chmod(0o600)
        return expected

    def cleanup(self, request):
        if set(request) != {'action','number','head','job'} or not re.fullmatch('[a-f0-9]{24}',request['job']):
            raise SourceError('invalid_cleanup_request')
        self.identity()
        pr=self.pr(request['number'])
        directory=Path(self.config['worktree_root'])/('pr-'+str(pr['number'])+'-'+request['job'])
        marker=directory.parent/(directory.name+'.json')
        if not directory.exists():return {'status':'already_absent'}
        expected={'head':request['head'],'job':request['job'],'cwd':str(directory)}
        if not marker.is_file() or json.loads(marker.read_text())!=expected or directory.is_symlink():
            raise SourceError('worktree_requires_inspection')
        git=self.config['git']
        if command([git,'-C',str(directory),'status','--porcelain']).strip():
            return {'status':'retained_dirty_worktree'}
        if command([git,'-C',str(directory),'rev-parse','HEAD']).strip()!=pr['head']:
            return {'status':'retained_unpublished_or_different_head'}
        command([git,'-C',self.config['checkout'],'worktree','remove',str(directory)])
        marker.unlink();return {'status':'removed_clean_published_worktree'}


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('config');args=parser.parse_args()
    try:
        config = json.loads(Path(args.config).read_text())
        request = json.loads(sys.stdin.buffer.readline(16001))
        source = GitHub(config)
        if request == {'action':'snapshot'}:
            result = source.snapshot()
        elif request.get('action') == 'prepare' and type(request.get('number')) is int and request['number'] > 0:
            result = source.prepare(request)
        elif request.get('action') == 'cleanup' and type(request.get('number')) is int and request['number'] > 0:
            result = source.cleanup(request)
        else:
            raise SourceError('invalid_source_request')
        print(json.dumps({'ok':True,'data':result},ensure_ascii=False))
    except (SourceError,OSError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired) as error:
        print(json.dumps({'ok':False,'code':str(error) if isinstance(error,SourceError) else 'source_error'}))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
