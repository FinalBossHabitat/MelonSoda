# 🍞 FrenchToast

Python(discord.py) 디스코드 봇 · 접두사 `ㅍ` · Render 배포 지원

## 기능

| 명령어 | 설명 | 권한 |
|---|---|---|
| `ㅍ움짤` + 이미지 | 이미지를 GIF 로 변환해 요청자 프로필·닉네임과 함께 임베드로 출력 | 누구나 |
| `ㅍ유저 [@멤버]` | 대상 멤버(생략하면 본인)의 프로필과 저장된 📌 어록 보기 | 누구나 |
| `ㅍ거울 <위|아래|왼쪽|오른쪽>` + 이미지 | 원본 이미지를 선택한 방향으로 반사해 붙여 출력 | 누구나 |
| `ㅍ입장설정 #채널 [메시지]` | 입장 메시지 채널/문구 설정 | 서버 관리 |
| `ㅍ퇴장설정 #채널 [메시지]` | 퇴장 메시지 채널/문구 설정 | 서버 관리 |
| `ㅍ입장끄기` / `ㅍ퇴장끄기` | 끄기 | 서버 관리 |
| `ㅍ입장테스트` / `ㅍ퇴장테스트` | 본인으로 미리 보내보기 | 서버 관리 |
| `ㅍ설정확인` | 현재 서버 설정 보기 | 서버 관리 |
| `ㅍ타임아웃 @유저 <시간> [사유]` | 지정 시간 타임아웃 (`30초` `10분` `2시간` `3일` `1시간30분`, 최대 28일), 시간이 지나면 자동 해제 | 멤버 타임아웃 |
| `ㅍ타임아웃해제 @유저` | 타임아웃 즉시 해제 | 멤버 타임아웃 |
| `ㅍ로그설정 #채널` / `ㅍ로그끄기` | 모든 채널의 메시지 작성·수정·삭제를 지정 채널에 기록 | 서버 관리 |
| `ㅍ안드로어 <글>` (`ㅍ안`) / `ㅍ역안드로어 <글>` (`ㅍ역안`) | 안: 영문 자판→한글 (dkssud → 안녕) / 역안: 한글→영문 자판 (안녕 → dkssud), 답장으로도 사용 가능 | 누구나 |
| `ㅍ역할메뉴 [단일\|다중] @역할... [제목]` | 드롭다운으로 역할을 받는 메시지 생성 (단일: 하나만, 다중: 여러 개 토글) | 역할 관리 |
| `ㅍ끝말잇기` | 버튼으로 참가자를 모아 끝말잇기 (혼자 시작하면 봇과 대결) | 누구나 |
| `ㅍ타자` / `ㅍ타자취소` | 한국어 문장 타자 연습 / 취소 | 누구나 |
| `ㅍ입장` / `ㅍ재생 <검색어 또는 SoundCloud 링크>` | 음성 채널 입장 및 SoundCloud 음악 재생 (검색 결과는 드롭다운에서 선택, 음악 파일 첨부 재생 지원) | 누구나 |
| `ㅍ일시정지` / `ㅍ계속` / `ㅍ배속 <0.5~2>` / `ㅍ스킵` | 재생 제어 | 누구나 |
| `ㅍ반복 [끄기\|곡\|목록]` / `ㅍ목록` / `ㅍ퇴장` | 반복 설정, 재생 목록 확인, 음성 채널 퇴장 | 누구나 |
| `/tts on` / `/tts off` | 현재 텍스트 채널의 채팅을 음성 채널에서 TTS로 읽기 | 누구나 |
| `/tts skip` | 현재 TTS 말하기 건너뛰기 | 누구나 |
| `/tts speed` / `/tts settings` | 사용자별 말하기 속도 설정·확인 (기본 속도 +25%) | 누구나 |
| `/tts mute @유저` / `/tts unmute @유저` | 지정한 사용자의 TTS 읽기를 뮤트·해제 | 서버 관리 |
| `ㅍtts 켜기` / `ㅍtts 끄기` / `ㅍtts스킵` | 접두사 방식도 계속 사용 가능 (`ㅍtt스킵`, `ㅍttskip`도 호환) | 누구나 |
| `ㅍ도움` / `ㅍ핑` | 도움말 / 지연시간 | 누구나 |

**`ㅍ움짤` 입력 방법**: 이미지 첨부, 이미지 URL, 커스텀 이모지, 또는 이미지가 있는 메시지에 답장하면서 `ㅍ움짤`.
뒤에 텍스트를 붙이면 캡션이 됩니다 (`ㅍ움짤 오늘 점심`). PNG/JPG/WEBP/GIF/APNG/BMP 지원 (움직이는 WEBP·APNG 도 애니메이션 유지).
서버 업로드 한도(기본 10MB)를 넘으면 자동으로 크기를 줄입니다. 봇에 **메시지 관리** 권한이 있으면 원본 명령 메시지는 지워집니다.

**`ㅍ거울` 입력 방법**: `ㅍ거울 위`, `ㅍ거울 아래`, `ㅍ거울 왼쪽`, `ㅍ거울 오른쪽` 중 하나를 입력하고 이미지를 첨부하거나 URL을 붙이세요. 이미지 메시지에 답장하며 사용해도 됩니다. GIF는 첫 프레임을 PNG로 처리합니다.

**메시지 치환자**: `{user}` 멘션 · `{name}` 닉네임 · `{username}` 아이디 · `{server}` 서버 이름 · `{count}` 인원 수
예) `ㅍ입장설정 #환영 {user}님 어서오세요! {server}의 {count}번째 멤버입니다 🎉`

**유저 어록**: 새 메시지에 📌 반응이 2개 이상 달리면 어록을 저장하고, 반응이 2개 미만으로 줄거나 메시지가 삭제되면 기록을 갱신합니다. 기록은 MongoDB에 저장되어 봇 재시작 후에도 유지됩니다. 기능을 켜기 전에 달린 반응은 자동으로 가져오지 않습니다. Render에서 어록을 유지하려면 `MONGODB_URI`를 설정해야 합니다.

## 1. 디스코드 봇 만들기

1. https://discord.com/developers/applications → **New Application** → 이름 `FrenchToast`
2. **Bot** 탭 → **Reset Token** 으로 토큰 복사 (= `DISCORD_TOKEN`)
3. 같은 Bot 탭의 **Privileged Gateway Intents** 에서 아래 두 개 **반드시 켜기**
   - `SERVER MEMBERS INTENT` (입장/퇴장 감지)
   - `MESSAGE CONTENT INTENT` (`ㅍ` 명령어 인식)
4. **OAuth2 → URL Generator**: scope `bot`, `applications.commands`, 권한 `Send Messages`, `Embed Links`, `Attach Files`, `Read Message History`, `View Channels`, `Connect`, `Speak`, `Manage Messages` → 생성된 URL 로 서버에 초대. `Manage Messages`는 끝말잇기 입력 메시지를 지우는 데 필요합니다.

음악 기능은 `yt-dlp`로 SoundCloud 음원을 찾고 FFmpeg와 Discord 음성 연결로 직접 재생합니다. 별도 Lavalink 서비스는 필요하지 않습니다. `ㅍ재생 <검색어>` 또는 SoundCloud 링크를 사용하세요. SoundCloud에서 재생 가능한 공개 트랙만 재생됩니다.

TTS는 Edge TTS의 고정된 한국어 기본 음성을 사용하며 API 키 설정은 필요하지 않습니다. 인터넷 연결로 온라인 음성 합성을 이용합니다. TTS를 켠 텍스트 채널에서 봇과 같은 음성 채널에 있는 사용자의 일반 채팅을 읽습니다. `/tts speed`로 사용자별 말하기 속도를 조절할 수 있고 기본값은 +25%입니다. 이모지는 이름으로 읽으며, `/tts skip`은 현재 TTS만 건너뜁니다. 서버 관리 권한이 있는 사용자는 `/tts mute`와 `/tts unmute`로 사용자별 읽기를 제어할 수 있습니다. `ㅍtts 켜기`와 같은 접두사 명령도 지원하며, 스킵 명령은 `ㅍtts스킵`으로 표기를 통일했습니다. 음악과 TTS는 FFmpeg 기반 PCM 믹서로 함께 재생됩니다. Edge TTS 서비스 정책이나 가용성 변경에 따라 동작이 달라질 수 있습니다.

Render에서 SoundCloud 검색에 HTTP 403이 발생하면 서비스 환경 변수 `SOUNDCLOUD_CLIENT_ID`에 SoundCloud 웹 플레이어의 공개 client ID(영문·숫자 32자)를 설정하세요. yt-dlp가 SoundCloud 홈페이지에서 이 값을 자동으로 가져오는데, Render 서버 요청이 차단되는 경우 환경 변수 값을 캐시에 넣어 홈페이지 요청을 건너뜁니다.

## 2. 설정 저장용 MongoDB (무료)

Render 무료 플랜은 디스크가 휘발성이라 재시작마다 파일이 사라집니다. 서버별 설정을 유지하려면:

1. https://www.mongodb.com/atlas 에서 무료(M0) 클러스터 생성
2. Database Access 에서 사용자 생성, Network Access 에 `0.0.0.0/0` 추가
3. Connect → Drivers → 연결 문자열 복사 (= `MONGODB_URI`, `<password>` 부분 교체)

## 3. Render 배포

1. 이 폴더를 GitHub 저장소로 push
2. Render 대시보드 → **New → Blueprint** → 저장소 선택 (`render.yaml` 자동 인식). Blueprint는 봇과 음악 재생에 필요한 FFmpeg를 포함한 단일 `frenchtoast` 서비스를 만듭니다.
3. `DISCORD_TOKEN`, `MONGODB_URI` 입력 → 배포
4. 배포가 끝나면 음성 채널에서 `ㅍ입장` 후 `ㅍ재생 <검색어>` 또는 SoundCloud 링크로 재생하세요. `ㅍ재생` 명령과 함께 음악 파일을 첨부하면 첨부 파일을 재생합니다.

### 24시간 깨어 있게 하기

Render 무료 Web Service 는 **15분간 HTTP 요청이 없으면 슬립**합니다. 무료 플랜에서 봇이 잠들면 Discord 명령에도 응답하지 않으므로, 계속 사용하려면 유료 인스턴스를 사용하세요.

Render 무료 인스턴스 시간은 워크스페이스 단위로 계산됩니다. Uptime 모니터로 무료 서비스의 슬립을 막을 수는 없습니다.

## 로컬 실행

로그는 콘솔에 출력되며 Render 대시보드의 `frenchtoast` 서비스 로그에서 확인할 수 있습니다. 기본 레벨은 `INFO`이고, 봇 상세 로그가 필요하면 `LOG_LEVEL=DEBUG`로 설정하세요. Render 무료 서비스의 로컬 파일은 재시작·재배포 후 보존되지 않으므로 로그 파일은 생성하지 않습니다.

```bash
python -m venv .venv
```
```bash
.venv\Scripts\activate
```
```bash
pip install -r requirements.txt
```
```bash
copy .env.example .env
```
`.env` 에 토큰을 넣고:
```bash
python main.py
```
로컬 음악 재생에는 FFmpeg가 설치되어 있어야 합니다. macOS는 `brew install ffmpeg`, Debian/Ubuntu는 `sudo apt install ffmpeg`로 설치할 수 있습니다. Render에서는 Docker 이미지에 FFmpeg가 포함됩니다.

## 구조

```
main.py            봇 진입점, 에러 처리
keep_alive.py      Render 용 HTTP 서버 (/ , /health)
cogs/welcome.py    입장/퇴장 메시지
cogs/gif.py        ㅍ움짤 GIF 변환
cogs/user_info.py ㅍ유저 프로필 및 어록
cogs/general.py    도움말, 핑
cogs/games.py      끝말잇기, 타자 연습
cogs/music.py      서버별 SoundCloud 검색 및 직접 재생
Dockerfile         봇과 FFmpeg를 포함한 단일 서비스 이미지
utils/storage.py   MongoDB / JSON 저장소
```
