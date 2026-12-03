import base64
import contextlib
from datetime import datetime
import io
import imaplib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pm_scraper.actions_runner import key_bytes, seal, unseal, persist, execute, Gmail, safe_error
from pm_scraper.state import State


class ActionsRunnerTests(unittest.TestCase):
 def setUp(self):
  self.enterContext(contextlib.redirect_stdout(io.StringIO()))
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
  self.root=Path(self.temp.name);self.data=self.root/'data';self.data.mkdir()
  State(self.data/'state.sqlite3').close()
  (self.data/'meta.json').write_text(json.dumps({'recipient':'test@example.org','attempts':{}}))
  self.key=os.urandom(32)
 def test_round_trip_and_tamper_rejection(self):
  encrypted=seal(self.data,self.key)
  self.assertNotIn(b'test@example.org',encrypted)
  out=self.root/'restored';unseal(encrypted,out,self.key)
  self.assertEqual((out/'state.sqlite3').read_bytes(),(self.data/'state.sqlite3').read_bytes())
  with self.assertRaises(Exception):unseal(encrypted[:-1]+bytes([encrypted[-1]^1]),self.root/'tampered',self.key)
 def test_growing_database_can_exceed_report_entry_limit(self):
  with sqlite3.connect(self.data/'state.sqlite3') as db:
   db.execute('CREATE TABLE audit_fixture (payload BLOB)')
   db.execute('INSERT INTO audit_fixture VALUES (zeroblob(131072))')
  out=self.root/'restored'
  with patch('pm_scraper.actions_runner.MAX_REPORT_ENTRY_BYTES', 65_536):
   unseal(seal(self.data,self.key),out,self.key)
   (self.data/'results.json').write_bytes(b'x' * 65_537)
   with self.assertRaisesRegex(ValueError, 'results.json exceeds the size limit'):
    seal(self.data,self.key)
  with sqlite3.connect(out/'state.sqlite3') as db:
   self.assertEqual(db.execute('SELECT length(payload) FROM audit_fixture').fetchone(), (131_072,))
 def test_invalid_key_rejected(self):
  with self.assertRaises(ValueError):key_bytes(base64.b64encode(b'bad').decode())
 def git(self,path,*args):
  return subprocess.check_output(['git','-C',str(path),*args],stderr=subprocess.PIPE,text=True).strip()
 def test_persistence_rejects_concurrent_writer(self):
  remote=self.root/'remote.git';subprocess.run(['git','init','--bare',str(remote)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
  first=self.root/'first';self.git(self.root,'clone',str(remote),str(first))
  self.git(first,'checkout','-b','runtime-state');self.git(first,'config','user.name','test');self.git(first,'config','user.email','test@example.org')
  persist(self.data,first,self.key,'bootstrap')
  second=self.root/'second';self.git(self.root,'clone','--branch','runtime-state',str(remote),str(second))
  self.git(second,'config','user.name','test');self.git(second,'config','user.email','test@example.org')
  persist(self.data,first,self.key,'newer')
  with self.assertRaises(subprocess.CalledProcessError):persist(self.data,second,self.key,'stale')
 def test_purge_removes_audit_from_active_checkpoint_without_sending(self):
  checkout,source,_=self.run_fixture(attempt={'status':'prepared','message_id':'receipt-fixture'})
  meta=(self.data/'meta.json').read_bytes()
  (self.data/'email.json').write_text('{"run_marker":"tiny-actions-123"}')
  (self.data/'audit.md').write_text('Old audit')
  (self.data/'results.json').write_text('{}')
  with sqlite3.connect(self.data/'state.sqlite3') as db:
   db.execute('CREATE TABLE comprehensive_run_audits (results_json TEXT)')
   db.execute('INSERT INTO comprehensive_run_audits VALUES (hex(zeroblob(131072)))')
   db.execute("INSERT INTO deliveries(id,created_at,keys_json) VALUES ('delivery-fixture','date','[]')")
  original_size=(self.data/'state.sqlite3').stat().st_size
  remote=self.root/'remote.git'
  self.git(self.root,'init','--bare',str(remote))
  self.git(checkout,'init','-b','runtime-state')
  self.git(checkout,'config','user.name','test');self.git(checkout,'config','user.email','test@example.org')
  self.git(checkout,'remote','add','origin',str(remote))
  (checkout/'state.enc').write_bytes(seal(self.data,self.key))
  self.git(checkout,'add','state.enc');self.git(checkout,'commit','-m','Legacy checkpoint')
  self.git(checkout,'push','origin','runtime-state')
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'234'}
  with patch.dict(os.environ,environment),patch.object(Gmail,'find') as find,patch.object(Gmail,'send') as send:
   self.assertEqual(execute(checkout,source,self.root/'output',purge_daily_audit=True),0)
  find.assert_not_called();send.assert_not_called()
  self.assertEqual(self.git(remote,'rev-parse','runtime-state'),self.git(checkout,'rev-parse','HEAD'))
  restored=self.root/'cleaned';unseal((checkout/'state.enc').read_bytes(),restored,self.key)
  self.assertEqual({path.name for path in restored.iterdir()}, {'state.sqlite3','meta.json','email.json'})
  self.assertEqual((restored/'meta.json').read_bytes(),meta)
  self.assertEqual((restored/'email.json').read_bytes(),(self.data/'email.json').read_bytes())
  self.assertLess((restored/'state.sqlite3').stat().st_size,original_size)
  with sqlite3.connect(restored/'state.sqlite3') as db:
   self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='comprehensive_run_audits'").fetchone())
   self.assertEqual(db.execute('SELECT id FROM deliveries').fetchall(), [('delivery-fixture',)])
 def test_market_only_persists_research_without_sending_or_changing_delivery_metadata(self):
  checkout,source,_=self.run_fixture()
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'234'}
  def archive(database, _):
   with sqlite3.connect(database) as db:
    db.execute('CREATE TABLE research_fixture (v TEXT)')
   return 1, {'order_book'}
  def checkpoint(folder, _checkout, key, _label):
   (checkout/'state.enc').write_bytes(seal(folder,key))
  with patch.dict(os.environ,environment),patch.object(Gmail,'find') as find,patch.object(Gmail,'send') as send, \
       patch('pm_scraper.investment.observations.archive_session',side_effect=archive), \
       patch('pm_scraper.actions_runner.persist',side_effect=checkpoint) as save:
   self.assertEqual(execute(checkout,source,self.root/'output',capture_market_only=True),0)
  find.assert_not_called();send.assert_not_called();save.assert_called_once()
  restored=self.root/'restored-capture'
  unseal((checkout/'state.enc').read_bytes(),restored,self.key)
  self.assertEqual((restored/'meta.json').read_bytes(),(self.data/'meta.json').read_bytes())
  with sqlite3.connect(restored/'state.sqlite3') as db:
   self.assertIsNotNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='research_fixture'").fetchone())
  self.assertEqual(json.loads((self.root/'output/summary.json').read_text())['delivery'],'not_sent')
 def test_xetra_review_intake_respects_immutable_report_and_never_touches_gmail(self):
  checkout,source,_=self.run_fixture(attempt={'status':'prepared','message_id':'receipt-fixture'})
  (source/'config/investment.json').write_text('{"order_size_eur":"250"}')
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'234'}
  payload=b'{"private":"review fixture"}'
  def store(database, actual, *, order_size):
   self.assertEqual((actual,order_size),(payload,'250'))
   with sqlite3.connect(database) as db:
    db.execute('CREATE TABLE IF NOT EXISTS research_fixture (v TEXT)')
  def checkpoint(folder, _checkout, key, _label):
   (checkout/'state.enc').write_bytes(seal(folder,key))
  with patch.dict(os.environ,environment),patch.object(Gmail,'find') as find,patch.object(Gmail,'send') as send, \
       patch('pm_scraper.investment.review_transport.fetch_review',return_value=payload) as fetch, \
       patch('pm_scraper.investment.xetra_live.store_review',side_effect=store), \
       patch('pm_scraper.actions_runner.persist',side_effect=checkpoint) as save:
   with self.assertRaisesRegex(ValueError,'cannot be combined'):
    execute(checkout,source,self.root/'output',send=True,xetra_review_digest='a'*64)
   fetch.assert_not_called()
   self.assertEqual(execute(checkout,source,self.root/'output',xetra_review_digest='a'*64),0)
   self.assertEqual(execute(checkout,source,self.root/'retry',xetra_review_digest='a'*64),0)
  find.assert_not_called();send.assert_not_called();save.assert_called_once()
  self.assertEqual(json.loads((self.root/'retry/summary.json').read_text()),
                   {'mode':'xetra_review','delivery':'not_sent','checkpoint_updated':False})
  self.assertNotIn(payload,(checkout/'state.enc').read_bytes())
  restored=self.root/'restored-review'
  unseal((checkout/'state.enc').read_bytes(),restored,self.key)
  self.assertEqual((restored/'meta.json').read_bytes(),(self.data/'meta.json').read_bytes())
 def run_fixture(self,send=False,attempt=None):
  if attempt:
   (self.data/'meta.json').write_text(json.dumps({'recipient':'test@example.org','attempts':{'123':attempt}}))
  checkout=self.root/'checkout';checkout.mkdir()
  encrypted=seal(self.data,self.key);(checkout/'state.enc').write_bytes(encrypted)
  source=self.root/'source';source.mkdir()
  (source/'config').mkdir()
  (source/'config/criteria.json').write_bytes((Path(__file__).parent/'fixtures/criteria.json').read_bytes())
  (source/'run.py').write_text('''import sys,json
from pathlib import Path
out=Path(sys.argv[sys.argv.index('--output')+1]);out.mkdir()
(out/'email.json').write_text(json.dumps({'subject':"Tiny's Daily Job Report",'run_marker':'fixture','body_markdown':'No matches.\\n- Saving: not saved\\n- Run marker: fixture','delivery_status':'not_sent'}))
(out/'results.json').write_text(json.dumps({'fixture':True,'arguments':sys.argv}))
(out/'report.md').write_text('Current audit')
raise SystemExit(2)
''')
  return checkout,source,encrypted
 def test_validation_never_sends_or_persists(self):
  checkout,source,encrypted=self.run_fixture()
  settings=source/'config/criteria.json';cfg=json.loads(settings.read_text())
  cfg['max_post_age_days']=5;settings.write_text(json.dumps(cfg))
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'123'}
  with patch.dict(os.environ,environment),patch('pm_scraper.actions_runner.git',return_value='abc'),patch('pm_scraper.actions_runner.persist') as save,patch.object(Gmail,'send') as send:
   code=execute(checkout,source,self.root/'output',False)
  self.assertEqual(code,0);save.assert_not_called();send.assert_not_called()
  self.assertEqual((checkout/'state.enc').read_bytes(),encrypted)
  restored=self.root/'validation';unseal((self.root/'output/validation.enc').read_bytes(),restored,self.key)
  draft=json.loads((restored/'email.json').read_text())
  arguments=json.loads((restored/'results.json').read_text())['arguments']
  self.assertEqual(arguments[arguments.index('--max-post-age-days')+1],'5')
  self.assertEqual(json.loads((restored/'meta.json').read_text())['attempts']['123']['freshness_days'],5)
  self.assertEqual(json.loads(settings.read_text())['max_post_age_days'],5)
  self.assertEqual(draft['run_marker'],'tiny-actions-123')
  self.assertIn('production state unchanged',draft['body_markdown'])
 def test_populated_dry_run_verification_is_private_and_never_sends(self):
  from test_investment_preview import populated_body
  checkout,source,encrypted=self.run_fixture()
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'123'}
  def attach(draft, *_args, **_kw):
   draft['body_markdown']=populated_body()
  with patch.dict(os.environ,environment),patch('pm_scraper.actions_runner.git',return_value='abc'), \
       patch('pm_scraper.investment.report.attach',side_effect=attach),patch.object(Gmail,'send') as send:
   self.assertEqual(execute(checkout,source,self.root/'output'),0)
  send.assert_not_called()
  self.assertEqual((checkout/'state.enc').read_bytes(),encrypted)
  self.assertNotIn('investment_buy_preview',(self.root/'output/summary.json').read_text())
  unseal((self.root/'output/validation.enc').read_bytes(),self.root/'private',self.key)
  draft=json.loads((self.root/'private/email.json').read_text())
  self.assertIn('XETR:TST',draft['body_markdown'])
  self.assertEqual(draft['investment_buy_preview']['status'],'verified')
 def test_delivery_checkpoints_before_send_and_saves_receipt(self):
  checkout,source,_=self.run_fixture()
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'123','GMAIL_ADDRESS':'sender@example.org','GMAIL_APP_PASSWORD':'fixture-only'}
  events=[]
  with patch.dict(os.environ,environment),patch('pm_scraper.actions_runner.git',return_value='abc'),patch('pm_scraper.actions_runner.persist',side_effect=lambda *args:events.append(args[-1])),patch.object(Gmail,'find',return_value=[]),patch.object(Gmail,'send',side_effect=lambda *args:events.append('SMTP')):
   code=execute(checkout,source,self.root/'output',True)
  self.assertEqual(code,0)
  self.assertEqual(events,['Prepare tiny-actions-123','Record send intent tiny-actions-123','SMTP','Receipt tiny-actions-123'])
 def test_a_second_run_skips_a_report_already_sent_for_the_lisbon_date(self):
  checkout,source,_=self.run_fixture(attempt={'status':'sent','report_date':'2026-07-12'})
  start=datetime.fromisoformat('2026-07-11T23:30:00+00:00')
  with patch.dict(os.environ,{'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'456'},clear=True), \
       patch('pm_scraper.actions_runner.datetime') as clock, patch.object(Gmail,'send') as send, \
       patch('pm_scraper.actions_runner.persist') as save, patch('pm_scraper.actions_runner.subprocess.run') as retrieve:
   clock.now.side_effect=start.astimezone
   self.assertEqual(execute(checkout,source,self.root/'output',True),0)
  send.assert_not_called();save.assert_not_called();retrieve.assert_not_called()
 def test_schedule_targets_six_lisbon_and_reuses_the_daily_message_id(self):
  checkout,source,_=self.run_fixture()
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'456',
               'GITHUB_EVENT_NAME':'schedule','GMAIL_ADDRESS':'sender@example.org','GMAIL_APP_PASSWORD':'fixture-only'}
  for iso, target in [('2026-07-12T03:33:00+00:00','2026-07-12T05:00:00+00:00'),
                      ('2026-12-02T04:33:00+00:00','2026-12-02T06:00:00+00:00')]:
   with self.subTest(iso=iso):
    start=datetime.fromisoformat(iso)
    receipts=[]
    def save_receipt(folder,*_):
     receipts.append(json.loads((folder/'meta.json').read_text())['attempts']['456'])
    with patch.dict(os.environ,environment),patch('pm_scraper.actions_runner.datetime') as clock, \
         patch('pm_scraper.actions_runner.time') as timer,patch('pm_scraper.actions_runner.git',return_value='abc'), \
         patch('pm_scraper.actions_runner.persist',side_effect=save_receipt), \
         patch.object(Gmail,'find',return_value=[]) as find,patch.object(Gmail,'send') as send:
     clock.now.side_effect=start.astimezone
     timer.time.return_value=start.timestamp()
     self.assertEqual(execute(checkout,source,self.root/'output',True),0)
    day=iso[:10]
    message_id=f'<tiny-daily-{day}@tiny-job-scraper.invalid>'
    find.assert_called_once_with(message_id)
    self.assertEqual(send.call_args.args[2],message_id)
    self.assertEqual(receipts[-1]['report_date'],day)
    self.assertEqual(receipts[-1]['send_at'],int(datetime.fromisoformat(target).timestamp()))
    timer.sleep.assert_called_once_with(87*60)
 def test_uncertain_send_never_automatically_repeats(self):
  checkout,source,_=self.run_fixture(attempt={'status':'sending'})
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'123','GMAIL_ADDRESS':'sender@example.org','GMAIL_APP_PASSWORD':'fixture-only'}
  with patch.dict(os.environ,environment),patch.object(Gmail,'find',return_value=[]),patch.object(Gmail,'send') as send:
   with self.assertRaisesRegex(RuntimeError,'uncertain'):execute(checkout,source,self.root/'output',True)
   send.assert_not_called()
 def test_combined_report_is_in_the_single_encrypted_delivery(self):
  checkout,source,_=self.run_fixture()
  (source/'config/daily-report.json').write_text('{}')
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'123','GMAIL_ADDRESS':'sender@example.org','GMAIL_APP_PASSWORD':'fixture-only'}
  with patch.dict(os.environ,environment),patch('pm_scraper.actions_runner.git',return_value='abc'),patch('pm_scraper.actions_runner.persist'),patch.object(Gmail,'find',return_value=[]),patch.object(Gmail,'send') as send,patch('pm_scraper.travel_report.build_report',return_value='# Weather and driving today\n\nForecast evidence\n') as forecast:
   self.assertEqual(execute(checkout,source,self.root/'output',True),0)
  forecast.assert_called_once();send.assert_called_once()
  draft=send.call_args.args[1]
  self.assertEqual(draft['subject'],'Corrida’s Daily Report')
  self.assertIn('Forecast evidence',draft['body_markdown'])
  self.assertIn('No matches.',draft['body_markdown'])
  self.assertEqual(draft['run_marker'],'tiny-actions-123')
 def test_prepared_retry_keeps_original_forecast_without_refetch(self):
  checkout,source,_=self.run_fixture(attempt={'status':'prepared','scraper_exit_code':2})
  (source/'config/daily-report.json').write_text('{}')
  draft={'subject':'Corrida’s Daily Report','run_marker':'tiny-actions-123','body_markdown':'Original forecast\n- Saving: pending'}
  (self.data/'email.json').write_text(json.dumps(draft))
  (checkout/'state.enc').write_bytes(seal(self.data,self.key))
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'123','GMAIL_ADDRESS':'sender@example.org','GMAIL_APP_PASSWORD':'fixture-only'}
  with patch.dict(os.environ,environment),patch('pm_scraper.actions_runner.git',return_value='abc'),patch('pm_scraper.actions_runner.persist'),patch.object(Gmail,'find',return_value=[]),patch.object(Gmail,'send') as send,patch('pm_scraper.travel_report.build_report') as forecast:
   self.assertEqual(execute(checkout,source,self.root/'output',True),0)
  forecast.assert_not_called();send.assert_called_once()
  self.assertIn('Original forecast',send.call_args.args[1]['body_markdown'])
 def test_sent_message_is_reconciled_without_retrieval_or_resend(self):
  checkout,source,_=self.run_fixture(attempt={'status':'sending'})
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'123','GMAIL_ADDRESS':'sender@example.org','GMAIL_APP_PASSWORD':'fixture-only'}
  with patch.dict(os.environ,environment),patch.object(Gmail,'find',return_value=['42']),patch('pm_scraper.actions_runner.persist'),patch.object(Gmail,'send') as send,patch('pm_scraper.actions_runner.subprocess.run') as retrieve:
   self.assertEqual(execute(checkout,source,self.root/'output',True),0)
   send.assert_not_called();retrieve.assert_not_called()

 def test_safe_authentication_diagnostic_does_not_disclose_server_details(self):
  diagnostic=safe_error(imaplib.IMAP4.error('[AUTHENTICATIONFAILED] Invalid credentials for private@example.org sensitive-value'))
  self.assertIn('rejected IMAP authentication',diagnostic)
  self.assertNotIn('private@example.org',diagnostic)
  self.assertNotIn('sensitive-value',diagnostic)
 def test_gmail_app_password_accepts_google_display_spacing(self):
  gmail=Gmail(' sender@example.org\n','abcd efgh ijkl mnop\n')
  self.assertEqual(gmail.address,'sender@example.org')
  self.assertEqual(gmail.password,'abcdefghijklmnop')

 def test_seven_day_runner_passes_override_without_changing_default(self):
  checkout,source,encrypted=self.run_fixture()
  environment={'STATE_ENCRYPTION_KEY':base64.b64encode(self.key).decode(),'GITHUB_RUN_ID':'123'}
  with patch.dict(os.environ,environment),patch('pm_scraper.actions_runner.git',return_value='abc'):
   self.assertEqual(execute(checkout,source,self.root/'output',False,7),0)
  restored=self.root/'validation';unseal((self.root/'output/validation.enc').read_bytes(),restored,self.key)
  args=json.loads((restored/'results.json').read_text())['arguments']
  self.assertEqual(args[args.index('--max-post-age-days')+1],'7')
  self.assertEqual(json.loads((restored/'meta.json').read_text())['attempts']['123']['freshness_days'],7)
  self.assertEqual(execute.__defaults__,(False,None))
  self.assertEqual((checkout/'state.enc').read_bytes(),encrypted)
