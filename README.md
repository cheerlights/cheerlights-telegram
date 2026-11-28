
# CheerLights Telegram Bot
This bot was created for use with Telegram. This is for the Offical CheerLights Bot.

It will allow you to get the current color and set a new color.

---

## Bot Commands

The following are the commands the bot will recognize.

| Command | Description | Example |
|---------|-------------|---------|
|/start|Displays the starting Keyboard to select functions with|/start|
|/cheerlights|Same as /start|/cheerlights|

The keyboard has two buttons: **Get Current Color** (shows the color the CheerLights are set to right now) and **Set Color** (shows a palette of the 11 CheerLights colors; tap one to set it).

## Installation/Setup

#### Installation Steps
1) Obtain API Keys
2) Clone Repo 
3) Set Connection Configuration
4) Install Dependencies
   a) install library dependencies (if not running in Docker)
   b) Build container (if using Docker)
5) Start Script
   a) Use run scripts below (if not running in Docker)
   b) Start Container (if running in Docker)

Remember that all the commands shared here are for Linux. So if you want you can run this on a Linux Server or even a Raspberry Pi.

If you want to run this on a Windows or Mac machine, you will need to install Python3 and be familiar installing from a requirements.txt.

#### Obtaining API Keys

The first step in this process will be obtaining the API keys that you need. Some of the services you choose to use may take a couple of days to approve the access to their API's, so you will want to start this step before installing the script. That way when you are done installing the script and are ready to configure, you have everything ready to go.

###### Telegram

- You will need to first need create a Telegram bot. If this is your first bot, you can use the [steps here](https://core.telegram.org/bots#6-botfather) and talk to @BotFather to create your bot. You will need the bot token for the bot you are using/creating and this can also be obtained from talking to @BotFather.
- Note that Influx DB provides some examples of what to look for. You can go to their page by [clicking here](https://docs.influxdata.com/kapacitor/v1.5/event_handlers/telegram/).
- Once the bot is created, it will display a Bot Token in the chat window. Copy this token somewhere as you will need it when you configure the bot later.

Once you have the token you need, you will eventually copy them into the appropriate places in the ```config.json``` file, but now we need to get the files and get things installed.


#### Installing the Script

The next step is installing the needed packages, cloning the repo to get the script and then installing the needed libraries for the script to work properly. 

There are two methods to run this script, Manually (bare metal essentially) or in Docker (Recommended)

##### Manual Installation

If you choose to not run this in Docker, you will need to take some steps to get this script installed. First we need to install some additional programs and the libraries that the script needs. The bot is tested with Python 3.13 and the library versions pinned in `requirements.txt`.

Please run the following commands:

```bash
sudo apt-get update && sudo apt-get -y upgrade && sudo apt-get -y dist-upgrade

sudo apt-get install python3 python3-pip git screen

git clone https://github.com/cheerlights/cheerlights-telegram

cd cheerlights-telegram

pip3 install -r requirements.txt
```

Now you have everything installed and are ready to configure the script. See the configuarion steps below.

##### Docker Configuration (Recommended)

To run using Docker, it is assumed you already have Docker and Docker compose installed on a host and working. There are plenty of installation instructions online to get Docker working.

Please run the following commands:

```bash
git clone https://github.com/cheerlights/cheerlights-telegram

cd cheerlights-telegram

mkdir data

cp config.example.json data/config.json
```

The ```docker-compose.yaml``` file mounts ```./data/config.json``` into the container, so the config file goes in the ```data``` folder next to the compose file. The ```image:``` line in the compose file names the maintainer's own container registry; if you build the image yourself (```docker compose build```) you can change it or ignore it. The container runs as an unprivileged user (uid 1000), so the config file must be readable by that user.


### Configure the Script
Once you have done that, you will need to edit the ```data/config.json``` file (copy ```config.example.json``` to ```data/config.json``` first; for a manual install the file can also sit next to the script) and configure the following:

```json
{
    "logging_enabled": true,
    "msg_wait_time": 30,
    "telegram": {
        "token": "TELEGRAM BOT TOKEN HERE"
    },
    "cl_wh": "CL WEBHOOK HERE",
    "wh_user": "CL WEBHOOK USER HERE",
    "wh_password": "CL WEBHOOK USER PASSWORD HERE",

    "database": {
    "rdbms_type": "mssql",
    "credentials": {
      "username": "DB USER NAME HERE",
      "password": "DB PASSWORD HERE",
      "host": "DB HOST HERE",
      "db": "LOGGING DB NAME HERE"
    }
  }

}
```
- ```logging_enabled```: This is ```true``` or ```false```. If true it is enabled and will log all messages sent through the bot. This does require a database system for this to work, and the bot will refuse to start if the database cannot be reached. If false, the bot does not connect to a database at all and the ```database``` section is not needed. Supported Databases are below.
- ```msg_wait_time```: This is the amount of time (in seconds) to delay letting a user send a message. This is to help with spamming. The wait is per Telegram user, and a color that could not be sent does not start the wait.
- ```Telegram```: This section is Telegram Settings.
    - ```Token```: This is the bot token gotten from BotFather.
- ```cl_wh```: This is the CheerLights Processor Webhook.
- ```wh_user```: Webhook User Name
- ```wh_password```: Webhook Password
- ```database```: This is the database connection configuration for logging.
    - ```rdbms_type```: this is the database system type. Supported types are:
        - mysql - MySQL/MariaDB
        - postgresql - PostgreSQL
        - mssql - MS SQL Server
        - sqlite - SQLite (built in Database with Python; only ```db``` is needed, as a file path)
    - ```credentials```: These are the credentials to connect to the database. These are not used if using the SQLite database connection type.
        - ```username```: SQL Username
        - ```password```: SQL Password
        - ```host```: ip address or FQDN of the host of the database server
        - ```db```: database name to use for logging. 
        - Note that if the Discord bot is being used, you should use the same database and credentials here.
        - Also note that you should not use a system administrator user/password. You should create a user/password that has the ability to create databases and tables and insert data into tables.

The secrets can also be given as environment variables instead of being stored in the file. A variable that is set and not empty is used instead of the file value:

| Environment variable | Replaces |
|---|---|
| ```TELEGRAM_BOT_TOKEN``` | ```telegram.token``` |
| ```CHEERLIGHTS_WEBHOOK_USER``` | ```wh_user``` |
| ```CHEERLIGHTS_WEBHOOK_PASSWORD``` | ```wh_password``` |
| ```DB_PASSWORD``` | ```database.credentials.password``` |

When the bot starts it checks the configuration and, if anything is missing or wrong, it exits and lists every problem it found.

Save the file once the settings have been configured.

### Running the Script

Once you have the config file edited, you will need to install the database (only when ```logging_enabled``` is true; it creates the database and the ```cheerlights_logs``` table if they are missing, and is safe to run again). Run this from the project folder:

```bash
python3 -m src.db_create
```
##### Manually Running

Start the bot by typing the following:

```bash
screen -R cheerlights-telegram-bot
```

Then in the new window:
```bash
cd cheerlights-telegram

python3 cheerlights_telegram_bot.py
```

Once that is done, hit ```CTRL-A-D``` to disconnect from the screen session. If something ever happens, you can reconnect to the session by typing:

```bash
screen -R cheerlights-telegram-bot
```

##### Running with Docker

```bash
docker compose build

docker compose up -d
```

Look at the container output with ```docker compose logs -f``` (the bot logs ```Bot Running...``` once it is polling).

### Logging

When ```logging_enabled``` is true, every Get Color and every successful Set Color is written to the ```cheerlights_logs``` table (the ```application``` column says ```telegram```; the table is shared with the other CheerLights bots). A Set Color that could not be sent to CheerLights is logged with a message ending in ```| webhook failed```. If the database cannot be written to while the bot is running, the user's command still works and the problem is written to the bot's log.

### Tests

An offline simulation (it uses a scratch SQLite database and a local stub server, and never contacts Telegram, the real webhook or your real config) is in ```tests```. Run it from the project folder:

```bash
python3 tests/test_bot_simulation.py
```
---

## Change Log

- 11/28/2026 - 3.0 Release
    - Configuration is checked at startup and every problem is listed; secrets can come from environment variables
    - Web requests have a timeout; a failed color change is reported to the user instead of being shown as a success and does not start the wait time
    - The wait time is now per Telegram user (it was per display name); two quick taps send only one color
    - A slow CheerLights response no longer freezes the bot for other users
    - Logging only connects to the database when ```logging_enabled``` is true; the log now records the Telegram user ID, and a color is logged after it was sent
    - Database setup is now ```python3 -m src.db_create``` (replaces ```db_setup.py```); passwords with special characters work
    - The current color is read over HTTPS
    - Pinned library versions for Python 3.13, new Dockerfile (non-root user), config in ```data/```, offline tests
- 11/25/2024 - 2.0 Release
    - Different Python Library
    - Multiple Database support for logging instead of text files
- 10/07/2022 - Initial Release 1.0
