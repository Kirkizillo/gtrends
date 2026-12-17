"""
Conexión a Turso por HTTP con la parte de la interfaz de libsql que usa este
proyecto: execute().fetchall() / fetchone() y commit().

Para equipos donde libsql no se puede instalar (Windows con Python reciente).
Cada execute() es una petición y se confirma sola: no hay transacciones.
"""
import requests


class TursoHTTP:
    def __init__(self, url: str, token: str):
        self._url = url.replace("libsql://", "https://") + "/v2/pipeline"
        self._session = requests.Session()
        self._session.headers["Authorization"] = f"Bearer {token}"

    @staticmethod
    def _encode(value):
        if value is None:
            return {"type": "null"}
        if isinstance(value, (bool, int)):
            return {"type": "integer", "value": str(int(value))}
        if isinstance(value, float):
            return {"type": "float", "value": value}
        return {"type": "text", "value": str(value)}

    @staticmethod
    def _decode(cell):
        kind, value = cell["type"], cell.get("value")
        return int(value) if kind == "integer" else float(value) if kind == "float" else value

    def execute(self, sql: str, params=()):
        statement = {"sql": sql, "args": [self._encode(p) for p in params]}
        resp = self._session.post(self._url, timeout=90, json={
            "requests": [{"type": "execute", "stmt": statement}, {"type": "close"}]})
        resp.raise_for_status()
        result = resp.json()["results"][0]
        if result["type"] == "error":
            raise RuntimeError(result["error"]["message"])
        return _Rows([tuple(self._decode(c) for c in row) for row in result["response"]["result"]["rows"]])

    def commit(self):
        pass

    def close(self):
        self._session.close()


class _Rows:
    def __init__(self, rows):
        self._rows = iter(rows)

    def fetchone(self):
        return next(self._rows, None)

    def fetchall(self):
        return list(self._rows)
