import asyncio
from .rag import build_index

if __name__ == '__main__':
    try:
        result = asyncio.run(build_index())
        print('INDEXATION TERMINÉE:', result)
    except Exception as exc:
        print(f'INDEXATION ÉCHOUÉE: {exc}')
        raise SystemExit(1)
