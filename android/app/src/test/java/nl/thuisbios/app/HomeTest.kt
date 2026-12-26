package nl.thuisbios.app

import org.junit.Assert.assertEquals
import org.junit.Test

class HomeTest {
    @Test fun onlyPrivateAddresses() {
        for (yes in listOf("http://192.168.1.10:8700", "http://100.101.102.103:8700", "http://tower:8700", "https://nas.tail1234.ts.net", "http://172.16.0.1"))
            assertEquals(yes, true, Home.isPrivate(yes))
        for (no in listOf("http://172.32.0.1", "http://8.8.8.8", "https://example.com", "http://100.128.0.1", "ftp://10.0.0.1", "http://[::1]", "file:///x",
            "http://evil.ts.net.example.com", "http://192.168.1.10@example.com", "http://192.168.1.999", "nonsense"))
            assertEquals(no, false, Home.isPrivate(no))
    }

    @Test fun tidy() {
        for ((given, want) in listOf("http://100.101.102.103" to "http://100.101.102.103:8700", "http://100.101.102.103:8700/#settings" to "http://100.101.102.103:8700",
            "http://media:9000/" to "http://media:9000", "https://nas.tail1234.ts.net" to "https://nas.tail1234.ts.net", "http://192.168.1.10@example.com" to "http://192.168.1.10@example.com"))
            assertEquals(want, Home.tidy(given))
    }

    @Test fun sameSite() {
        assertEquals(true, Home.sameSite("https://a.example/x#y", "https://A.example:443"))
        for (other in listOf("http://a.example", "https://a.example:444", "https://a.example.evil.example", "https://a.example@evil.example"))
            assertEquals(other, false, Home.sameSite(other, "https://a.example"))
    }

    /** Worked out with Python, which the server runs on. */
    @Test fun proof() = assertEquals("dba23fcd1f8529369c583ac8165bc0abb8abf22206df6e75a0163bd61395a719", Home.prove("00ff".repeat(16), "0123456789abcdef".repeat(2)))
}
