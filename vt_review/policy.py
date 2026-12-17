"""Offline B2 review features and accounting, adapted from the team baseline.

Source and original notices are listed in README.md and LICENSE-CODE.
"""

from collections import defaultdict
import math

CHANNELS=('II','V','PLETH')


STATUSES={'scorable','already_missing','unsupported_no_ecg_after_ablation'}


def flatten_ablation(rows, expected_n=None):
 """Strict B2-style CSV verification, return 1 row per event with policy features.

    Does not assume scores are calibrated probabilities. Empty numeric fields only
    allowed when scenario is not scorable.
 """
 if not rows:raise ValueError('Empty ablation CSV')
 by=defaultdict(dict)
 for r in rows:
  event=r['event'];ch=r['drop_channel'];status=r['status']
  if ch not in CHANNELS or status not in STATUSES:raise ValueError(f'Unknown B2 channel/status {event}/{ch}/{status}')
  if ch in by[event]:raise ValueError(f'Duplicate {event}/{ch}')
  if not event or not r.get('record'):raise ValueError('Missing event/record')
  by[event][ch]=r
 if expected_n is not None and len(by)!=expected_n:raise ValueError(f'Wrong number of events {len(by)} vs {expected_n}')
 flat=[]
 for event,channels in sorted(by.items()):
  if set(channels)!=set(CHANNELS):raise ValueError(f'Channel rows missing {event}')
  r0=channels['II'];record=r0['record'];label=int(r0['label']);b=float(r0['baseline_mean_score']);mask=r0['original_mask']
  if label not in (0,1) or not math.isfinite(b) or not 0<=b<=1 or len(mask)!=3 or any(c not in '01' for c in mask):
   raise ValueError(f'Invalid baseline/label/mask {event}')
  if sum(int(c) for c in mask[:2])<1:raise ValueError(f'Original ECG absent {event}')
  any_flip=False;unsupported=False;deltas=[]
  for ci,ch in enumerate(CHANNELS):
   r=channels[ch]
   if r['record']!=record or int(r['label'])!=label or r['original_mask']!=mask or abs(float(r['baseline_mean_score'])-b)>1e-6:
    raise ValueError(f'Contradictory per-event rows {event}/{ch}')
   status=r['status'];present=mask[ci]=='1'
   expected_status=('already_missing' if not present else 'unsupported_no_ecg_after_ablation' if ci<2 and sum(int(c) for c in mask[:2])==1 else 'scorable')
   if status!=expected_status:raise ValueError(f'Unexpected B2 status {event}/{ch}: {status} expected={expected_status}')
   if status=='scorable':
    a=float(r['ablated_mean_score']);delta=abs(a-b)
    if not (math.isfinite(a) and 0<=a<=1) or abs(delta-float(r['abs_score_change']))>2e-6:raise ValueError(f'Bad B2 delta {event}/{ch}')
    flip=int((a>=.5)!=(b>=.5))
    if flip!=int(r['prediction_flip']):raise ValueError(f'Incorrect flip {event}/{ch}')
    any_flip|=bool(flip);deltas.append(delta)
   elif status=='unsupported_no_ecg_after_ablation':
    unsupported=True
    if r.get('ablated_mean_score') or r.get('abs_score_change') or r.get('prediction_flip'):raise ValueError('Unsupported must have blank score')
   else:
    if r.get('ablated_mean_score') or r.get('abs_score_change') or r.get('prediction_flip'):raise ValueError('Missing must have blank score')
  flat.append({'event':event,'record':record,'label':label,'baseline_score':b,'baseline_pred':int(b>=.5),
               'baseline_fn':int(label==1 and b<.5),'baseline_fp':int(label==0 and b>=.5),
               'original_mask':mask,'max_delta':max(deltas) if deltas else 0.0,
               'margin':abs(b-.5),'any_flip':int(any_flip),'unsupported':int(unsupported)})
 return flat


def flagged(row,policy):
 return bool(row['unsupported'] or
             (policy['use_flip'] and row['any_flip']) or
             row['max_delta']>=policy['delta_threshold'] or
             row['margin']<=policy['margin_threshold'])


def policy_metrics(events,policy):
 n=len(events); reviewed=[r for r in events if flagged(r,policy)];nfn=sum(r['baseline_fn'] for r in events)
 fnrev=sum(r['baseline_fn'] for r in reviewed);positive=sum(r['label'] for r in reviewed)
 fpall=sum(r['baseline_fp'] for r in events)
 out={'total_events':n,'review_count':len(reviewed),'review_fraction':len(reviewed)/n,
      'review_TRUE':positive,'review_FALSE':len(reviewed)-positive,
      'baseline_fn':nfn,'fn_reviewed':fnrev,'fn_unreviewed':nfn-fnrev,
      'fn_capture_fraction':fnrev/nfn if nfn else None,
      'baseline_fp':fpall,'fp_reviewed':sum(r['baseline_fp'] for r in reviewed),
      'originally_correct_reviewed':sum((1-r['baseline_fn']-r['baseline_fp']) for r in reviewed),
      'nonreviewed_count':n-len(reviewed),'nonreviewed_predicted_false':sum((not flagged(r,policy)) and not r['baseline_pred'] for r in events),
      'nonreviewed_fn_count':nfn-fnrev}
 return out
