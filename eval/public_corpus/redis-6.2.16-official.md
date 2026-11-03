# Redis 6.2.16 官方配置示例摘录

适用型号：redis；资料版本：6.2.16。这些是官方redis.conf示例中的配置值，不代表当前虚拟机运行值。
来源：https://raw.githubusercontent.com/redis/redis/ad950e4c32d9ebff932f157cfad135bde4fadce4/redis.conf
源文件SHA256：bc66f82d77e08611bb7c09c4878c0c0a1ae1a89c85e9947a92565b7d7a286c28
授权：Redis BSD许可证，见同目录REDIS_COPYING。

## port

官方源文件第98行；配置值为 `6379`。

```text
# Accept connections on the specified port, default is 6379 (IANA #815344).
# If port 0 is specified Redis will not listen on a TCP socket.
port 6379

```

## timeout

官方源文件第119行；配置值为 `0`。

```text

# Close the connection after a client is idle for N seconds (0 to disable)
timeout 0

```

## tcp-keepalive

官方源文件第136行；配置值为 `300`。

```text
# A reasonable value for this option is 300 seconds, which is the new
# Redis default starting with Redis 3.2.1.
tcp-keepalive 300

```

## databases

官方源文件第329行；配置值为 `16`。

```text
# a different one on a per-connection basis using SELECT <dbid> where
# dbid is a number between 0 and 'databases'-1
databases 16

```

## rdbcompression

官方源文件第406行；配置值为 `yes`。

```text
# If you want to save some CPU in the saving child set it to 'no' but
# the dataset will likely be bigger if you have compressible values or keys.
rdbcompression yes

```

## appendonly

官方源文件第1254行；配置值为 `no`。

```text
# Please check https://redis.io/topics/persistence for more information.

appendonly no

```

## appendfsync

官方源文件第1284行；配置值为 `everysec`。

```text

# appendfsync always
appendfsync everysec
# appendfsync no
```

## replica-read-only

官方源文件第528行；配置值为 `yes`。

```text
# security of read only replicas using 'rename-command' to shadow all the
# administrative / dangerous commands.
replica-read-only yes

```

## list-max-ziplist-size

官方源文件第1732行；配置值为 `-2`。

```text
# The highest performing option is usually -2 (8 Kb size) or -1 (4 Kb size),
# but if your use case is unique, adjust the settings as necessary.
list-max-ziplist-size -2

```

## hash-max-ziplist-entries

官方源文件第1716行；配置值为 `512`。

```text
# small number of entries, and the biggest entry does not exceed a given
# threshold. These thresholds can be configured using the following directives.
hash-max-ziplist-entries 512
hash-max-ziplist-value 64
```
