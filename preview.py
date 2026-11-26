"""Adapter for the managed internal preview CLI; no deployment."""
import argparse
from pathlib import Path
import app

parser=argparse.ArgumentParser()
parser.add_argument('--host',default='127.0.0.1')
parser.add_argument('--port',type=int,default=4173)
parser.add_argument('--strictPort',action='store_true')
args=parser.parse_args()
database=app.ROOT/'data'/'pokladna.sqlite3'
if not database.is_file():
    raise SystemExit('Najprv spustite python app.py init-demo --sample.')
cashbook=app.Cashbook(database)
cashbook.initialize()
server=app.serve(cashbook,args.host,args.port)
print(f'KBM Pokladňa TEST: http://{args.host}:{server.server_port}',flush=True)
try:
    server.serve_forever()
except KeyboardInterrupt:
    pass
finally:
    server.server_close()
