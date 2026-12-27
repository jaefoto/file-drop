# 파일 전달

발표 파일을 강의실 PC 같은 다른 컴퓨터로 옮길 때 쓰는 작은 웹 서비스입니다. 받는 컴퓨터에서 메일이나 메신저에 로그인하지 않고, 네 자리 코드만 입력해 파일을 내려받습니다.

직접 쓰려고 만들어 개인 서버에서 운영하고 있습니다. AI 코딩 도구를 활용해 만들었습니다. 이 저장소는 운영 주소와 설정을 뺀 공개용 사본입니다.

| 보내기 | 업로드 완료 | 받기 |
|---|---|---|
| ![보낼 파일을 고른 화면](docs/send.png) | ![수령 코드가 나온 화면](docs/sent.png) | ![받을 파일 목록 화면](docs/share.png) |

## 사용 흐름

1. 관리자가 PIN으로 로그인해 파일을 올립니다.
2. 네 자리 수령 코드와 다운로드 링크가 나옵니다.
3. 받는 컴퓨터에서 코드를 입력하거나 링크를 열어 파일을 받습니다.
4. 보관 기간이 지나면 파일이 자동으로 지워집니다. 기간은 1~30일이고 기본은 3일입니다.

한 번에 15개, 합계 2 GiB까지 올릴 수 있습니다. 서버 전체 보관 한도는 20 GiB입니다.

## 신경 쓴 부분

- **대용량 업로드:** 받은 파일을 메모리에 쌓지 않고 임시 폴더에 바로 씁니다. 모두 받은 뒤에만 폴더 이름을 바꿔 공개합니다.
- **중단 복구:** 업로드나 삭제 도중 서버가 멈춰도 다음 정리 때 데이터베이스와 실제 파일을 맞춥니다. 색인이 사라진 상태에서는 남은 파일을 지우지 않고 시작을 멈춥니다.
- **시도 제한:** PIN과 수령 코드를 여러 번 틀리면 잠시 막습니다. 다운로드 링크에는 추측하기 어려운 무작위 값을 씁니다.
- **권한 분리:** 올리기, 목록 보기, 삭제는 로그인한 관리자만 할 수 있습니다. PIN은 해시만 서버에 두고, 다른 사이트에서 보낸 요청은 거절합니다.
- **한글 파일 이름:** macOS가 자모를 나눠 보낸 이름을 합쳐서 저장합니다.

## 구성

| 파일 | 역할 |
|---|---|
| `app.py` | 업로드, 코드 조회, 다운로드, 만료 정리 (Flask, SQLite) |
| `owner.py` | PIN 로그인과 세션 |
| `static/` | 화면 (프레임워크 없는 HTML, CSS, JavaScript) |
| `file-drop.service` | systemd 서비스 예시 |
| `test_*.py` | 자동 시험 48개 |

## 로컬 실행

macOS 또는 Linux와 Python 3.14에서 확인했습니다. 화면은 Chrome으로 확인했습니다.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
mkdir -p local/credentials
.venv/bin/python -c "import getpass, werkzeug.security as s; print(s.generate_password_hash(getpass.getpass('4자리 PIN: ')))" > local/credentials/admin-pin.hash
CREDENTIALS_DIRECTORY="$PWD/local/credentials" DROP_DATA="$PWD/local/data" \
  .venv/bin/gunicorn --bind 127.0.0.1:8000 --workers 1 --threads 8 --no-control-socket app:app
```

보내기는 `http://localhost:8000/f/send`, 받기는 `http://localhost:8000/f`에서 엽니다.

시험은 `.venv/bin/python -m unittest`로 실행합니다.

## 서버에 올릴 때

HTTPS 리버스 프록시 뒤에서 실행합니다. `file-drop.service`의 `files.example.com`을 자기 주소로 바꾸고, 프록시에서 `/`를 `/f`로 연결합니다. `DROP_TRUST_PROXY=1`을 쓰면 프록시가 `X-Forwarded-For`와 `X-Classdrop-Client-IP`를 실제 접속 주소로 덮어써야 시도 제한이 제대로 동작합니다.

## 라이선스

[MIT](LICENSE)
