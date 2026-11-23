"""A small list of common passwords of 12 or more characters, compared in lower case.

It catches the obvious choices. It is not a breach corpus; length is the main defence.
"""

COMMON_PASSWORDS = frozenset("""
123456789012 1234567890123 12345678901234 123456123456 123123123123 111111111111 000000000000
121212121212 987654321098 147258369147 123456789abc 1q2w3e4r5t6y 1qaz2wsx3edc qwertyuiopas
qwertyuiop12 qwerty123456 qwertyqwerty asdfghjklasd zxcvbnmzxcvb abcdefghijkl abc123abc123
abcd1234abcd password1234 password123! password12345 passwordpassword p@ssword1234 p@ssw0rd1234
passw0rd1234 iloveyou1234 iloveyouiloveyou letmein12345 welcome12345 welcome123456 changeme1234
administrator administrator1 admin1234567 adminadmin12 adminadmin123 rootroot1234 trustno1trustno1
sunshine1234 football1234 baseball1234 superman1234 dragon123456 monkey123456 princess1234
starwars1234 whatever1234 correcthorsebatterystaple correct horse battery staple
watchpost123 watchpost1234 camera123456 security1234 cctvcctv1234
""".split()) | {"correct horse battery staple"}
