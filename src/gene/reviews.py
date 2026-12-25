"""References and routing for explicit owner reviews, independent of model output."""

import hashlib
import json


def request_reference(job):
    fields = {key: job[key] for key in ('id', 'guild_id', 'user_id', 'source_id', 'source_url', 'body')}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def pending_review(job, active_sha):
    if job['state'] == 'awaiting_owner':
        return 'intake', request_reference(job)
    proposal = job.get('proposal')
    if job['state'] == 'review' and proposal and proposal['base_sha'] == active_sha:
        return 'release', proposal['sha']
    return None


def pending_notice(job, active_sha):
    review = pending_review(job, active_sha)
    if review:
        return review
    if job['state'] == 'review' and job.get('proposal') and job['proposal']['base_sha'] != active_sha:
        return 'stale', hashlib.sha256((job['proposal']['sha']+active_sha).encode()).hexdigest()
    if job['state'] not in ('queued', 'building', 'approved', 'deploying', 'deployed',
                            'failed', 'needs_attention', 'rejected'):
        return None
    fields = {key: job.get(key) for key in ('id', 'state', 'progress', 'result', 'approved_sha')}
    return 'status', hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
