"""Deterministic next-action detection. Repository content is reference data."""
import hashlib
import json


def encoded(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def event(kind, value):
    return kind+':'+digest(value)


def external(row, author):
    return row.get('author') not in {None,author,'github-actions[bot]'}


def approval_held_runs(pr):
    return [run for run in pr['runs']
            if 'action_required' in (run.get('status'), run.get('conclusion'))]


def events(pr, author):
    """Stable event keys; a worker's own replies/check polling cannot make a loop."""
    result = {}
    unresolved = {t['comments']['nodes'][0]['id'] for t in pr['threads']
        if not t['isResolved'] and t.get('comments',{}).get('nodes')}
    node_ids={row['id']:row.get('node_id') for row in pr['review_comments']}
    for row in pr['review_comments']:
        if external(row,author) and (row.get('node_id') in unresolved or node_ids.get(row.get('in_reply_to_id')) in unresolved):
            result[event('review-comment',[row['id'],row.get('updated_at'),row.get('body')])] = 'Review comment '+str(row['id'])
    latest = {}
    for row in pr['reviews']:
        who = row.get('author')
        if who and (who not in latest or (row.get('submitted_at') or '',row['id']) > (latest[who].get('submitted_at') or '',latest[who]['id'])):
            latest[who] = row
    for row in latest.values():
        if external(row,author) and row['state'] in {'CHANGES_REQUESTED','COMMENTED'} and row.get('body','').strip():
            result[event('review',[row['id'],row.get('body'),row.get('state')])] = 'Review '+str(row['id'])
    for row in pr['comments']:
        if external(row,author):
            result[event('conversation',[row['id'],row.get('updated_at'),row.get('body')])] = 'Conversation comment '+str(row['id'])
    held_suites = {run['check_suite_id'] for run in approval_held_runs(pr)
                   if run.get('check_suite_id') is not None}
    for row in pr['checks']:
        conclusion = row.get('conclusion')
        # A startup failure in a held suite cannot establish a code failure.
        if conclusion == 'STARTUP_FAILURE' and row.get('check_suite_id') in held_suites:
            continue
        if conclusion in {'FAILURE', 'TIMED_OUT', 'STARTUP_FAILURE'}:
            result[event('check',[pr['head'],row['id'],row.get('completed_at'),row['conclusion']])] = 'Check failed: '+row['name']
    latest_status = {}
    for row in pr['statuses']:
        old = latest_status.get(row['context'])
        if old is None or row['id'] > old['id']:
            latest_status[row['context']] = row
    for row in latest_status.values():
        if row['state'] in {'failure','error'}:
            result[event('status',[pr['head'],row['id'],row['state']])] = 'Status failed: '+row['context']
    if pr['mergeable'] is False or pr.get('merge_state') == 'dirty':
        result[event('conflict',[pr['head'],pr['base_sha']])] = 'Resolve a confirmed merge conflict'
    return result


def held(pr):
    # Assignees commonly include QA/reviewers, not active code editors.
    labels = set(pr['labels'])
    return sorted(labels & {'in-progress','blocked','do-not-merge','qa'})


def classify(pr, outstanding):
    if pr['draft']:
        return {'state':'draft','reasons':['draft PR']}
    if held(pr):
        return {'state':'waiting_external','reasons':['existing hold: '+', '.join(held(pr))]}
    approval_reasons = ['maintainer must authorize workflows'] if approval_held_runs(pr) else []
    if outstanding:
        return {'state':'needs_action','reasons':list(outstanding.values())[:8]+approval_reasons}
    reasons = approval_reasons
    if pr['review_decision'] != 'APPROVED' or 'changes-requested' in pr['labels']:
        reasons.append('review or re-review required')
    if 'needs-triage' in pr['labels']:
        reasons.append('maintainer triage required')
    if 'needs-human-qa' in pr['labels'] and 'qa-approved' not in pr['labels']:
        reasons.append('human QA required')
    if 'needs-qa' in pr['labels'] and 'skip-qa' not in pr['labels'] and 'qa-approved' not in pr['labels']:
        reasons.append('QA approval required')
    if any(r.get('status') != 'COMPLETED' for r in pr['checks']):
        reasons.append('CI is still running')
    if pr['mergeable'] is None:
        reasons.append('mergeability is not known yet')
    # No claim of merge readiness from green-looking metadata alone: exact required
    # checks/rulesets and maintainer decisions remain independent merge gates.
    return {'state':'waiting_external' if reasons else 'no_known_author_action',
        'reasons':reasons or ['no unhandled author action detected; merge gates still apply']}


def pending(pr, ledger, author):
    all_events = events(pr,author)
    if not ledger:
        all_events[event('initial',pr['number'])] = 'Initial review/follow-up triage for this PR'
    elif ledger.get('head') != pr['head']:
        all_events[event('head',pr['head'])] = 'PR head changed outside the last completed follow-up'
    if ledger and ledger.get('operator_request'):
        request=ledger['operator_request']
        all_events[event('operator',request['request_key'])]='Operator decision: '+request['reason']
    handled = set((ledger or {}).get('handled',[]))
    return {key:value for key,value in all_events.items() if key not in handled}
