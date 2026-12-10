/* Lockstep ZMQ IQ fan-out: 1 gNB + 2 srsUE. REQ_RELAXED avoids sticky UL timeouts. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <pthread.h>
#include <zmq.h>

static char gnb_tx[128], gnb_rx[128], ue1_tx[128], ue1_rx[128], ue2_tx[128], ue2_rx[128];
static size_t g_last_n = 15360;
static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;

static void *dl_thread(void *arg) {
  void *ctx = arg;
  void *req = zmq_socket(ctx, ZMQ_REQ);
  void *rep1 = zmq_socket(ctx, ZMQ_REP);
  void *rep2 = zmq_socket(ctx, ZMQ_REP);
  int linger = 0;
  zmq_setsockopt(req, ZMQ_LINGER, &linger, sizeof(linger));
  zmq_setsockopt(rep1, ZMQ_LINGER, &linger, sizeof(linger));
  zmq_setsockopt(rep2, ZMQ_LINGER, &linger, sizeof(linger));
  while (zmq_connect(req, gnb_tx) != 0)
    sleep(1);
  if (zmq_bind(rep1, ue1_rx) != 0) {
    perror("ue1_rx");
    exit(1);
  }
  if (zmq_bind(rep2, ue2_rx) != 0) {
    perror("ue2_rx");
    exit(1);
  }
  fprintf(stderr, "[c-broker] DL ready\n");
  zmq_pollitem_t items[2] = {{rep1, 0, ZMQ_POLLIN, 0}, {rep2, 0, ZMQ_POLLIN, 0}};
  unsigned char *buf = NULL;
  size_t cap = 0;
  while (1) {
    zmq_poll(items, 2, -1);
    int w1 = 0, w2 = 0;
    if (items[0].revents & ZMQ_POLLIN) {
      zmq_recv(rep1, NULL, 0, 0);
      w1 = 1;
    }
    if (items[1].revents & ZMQ_POLLIN) {
      zmq_recv(rep2, NULL, 0, 0);
      w2 = 1;
    }
    if (!w1 || !w2) {
      zmq_poll(items, 2, 1);
      if (!w1 && (items[0].revents & ZMQ_POLLIN)) {
        zmq_recv(rep1, NULL, 0, 0);
        w1 = 1;
      }
      if (!w2 && (items[1].revents & ZMQ_POLLIN)) {
        zmq_recv(rep2, NULL, 0, 0);
        w2 = 1;
      }
    }
    zmq_send(req, "", 0, 0);
    zmq_msg_t msg;
    zmq_msg_init(&msg);
    zmq_msg_recv(&msg, req, 0);
    size_t n = zmq_msg_size(&msg);
    if (n > cap) {
      free(buf);
      buf = malloc(n);
      cap = n;
    }
    memcpy(buf, zmq_msg_data(&msg), n);
    zmq_msg_close(&msg);
    pthread_mutex_lock(&g_mu);
    g_last_n = n ? n : g_last_n;
    pthread_mutex_unlock(&g_mu);
    if (w1)
      zmq_send(rep1, buf, n, 0);
    if (w2)
      zmq_send(rep2, buf, n, 0);
  }
  return NULL;
}

static size_t pull_ue(void *sock, unsigned char **buf, size_t *cap) {
  if (zmq_send(sock, "", 0, ZMQ_DONTWAIT) != 0)
    return 0;
  zmq_msg_t msg;
  zmq_msg_init(&msg);
  if (zmq_msg_recv(&msg, sock, 0) < 0) {
    zmq_msg_close(&msg);
    return 0;
  }
  size_t n = zmq_msg_size(&msg);
  if (n > *cap) {
    free(*buf);
    *buf = malloc(n);
    *cap = n;
  }
  memcpy(*buf, zmq_msg_data(&msg), n);
  zmq_msg_close(&msg);
  return n;
}

static void *ul_thread(void *arg) {
  void *ctx = arg;
  void *req1 = zmq_socket(ctx, ZMQ_REQ);
  void *req2 = zmq_socket(ctx, ZMQ_REQ);
  void *rep = zmq_socket(ctx, ZMQ_REP);
  int linger = 0, to = 2, relaxed = 1, corr = 1;
  zmq_setsockopt(req1, ZMQ_LINGER, &linger, sizeof(linger));
  zmq_setsockopt(req2, ZMQ_LINGER, &linger, sizeof(linger));
  zmq_setsockopt(rep, ZMQ_LINGER, &linger, sizeof(linger));
  zmq_setsockopt(req1, ZMQ_RCVTIMEO, &to, sizeof(to));
  zmq_setsockopt(req2, ZMQ_RCVTIMEO, &to, sizeof(to));
  zmq_setsockopt(req1, ZMQ_SNDTIMEO, &to, sizeof(to));
  zmq_setsockopt(req2, ZMQ_SNDTIMEO, &to, sizeof(to));
  zmq_setsockopt(req1, ZMQ_REQ_RELAXED, &relaxed, sizeof(relaxed));
  zmq_setsockopt(req2, ZMQ_REQ_RELAXED, &relaxed, sizeof(relaxed));
  zmq_setsockopt(req1, ZMQ_REQ_CORRELATE, &corr, sizeof(corr));
  zmq_setsockopt(req2, ZMQ_REQ_CORRELATE, &corr, sizeof(corr));
  while (zmq_connect(req1, ue1_tx) != 0)
    sleep(1);
  while (zmq_connect(req2, ue2_tx) != 0)
    sleep(1);
  if (zmq_bind(rep, gnb_rx) != 0) {
    perror("gnb_rx");
    exit(1);
  }
  fprintf(stderr, "[c-broker] UL ready\n");
  unsigned char *b1 = NULL, *b2 = NULL, *out = NULL, *silence = NULL;
  size_t c1 = 0, c2 = 0, co = 0, cs = 0;
  while (1) {
    zmq_recv(rep, NULL, 0, 0);
    size_t n1 = pull_ue(req1, &b1, &c1);
    size_t n2 = pull_ue(req2, &b2, &c2);
    pthread_mutex_lock(&g_mu);
    size_t need = g_last_n;
    pthread_mutex_unlock(&g_mu);
    if (n1 && n2) {
      size_t n = n1 < n2 ? n1 : n2;
      if (n > co) {
        free(out);
        out = malloc(n);
        co = n;
      }
      for (size_t i = 0; i + 7 < n; i += 8) {
        float i1, q1, i2, q2;
        memcpy(&i1, b1 + i, 4);
        memcpy(&q1, b1 + i + 4, 4);
        memcpy(&i2, b2 + i, 4);
        memcpy(&q2, b2 + i + 4, 4);
        i1 += i2;
        q1 += q2;
        memcpy(out + i, &i1, 4);
        memcpy(out + i + 4, &q1, 4);
      }
      zmq_send(rep, out, n, 0);
    } else if (n1) {
      zmq_send(rep, b1, n1, 0);
    } else if (n2) {
      zmq_send(rep, b2, n2, 0);
    } else {
      if (need > cs) {
        free(silence);
        silence = calloc(1, need);
        cs = need;
      }
      zmq_send(rep, silence, need, 0);
    }
  }
  return NULL;
}

int main(void) {
  const char *GNB = getenv("GNB_HOST") ? getenv("GNB_HOST") : "10.28.0.11";
  const char *U1 = getenv("UE1_HOST") ? getenv("UE1_HOST") : "10.28.0.21";
  const char *U2 = getenv("UE2_HOST") ? getenv("UE2_HOST") : "10.28.0.22";
  snprintf(gnb_tx, sizeof(gnb_tx), "tcp://%s:2000", GNB);
  snprintf(gnb_rx, sizeof(gnb_rx), "tcp://0.0.0.0:2001");
  snprintf(ue1_rx, sizeof(ue1_rx), "tcp://0.0.0.0:2100");
  snprintf(ue2_rx, sizeof(ue2_rx), "tcp://0.0.0.0:2200");
  snprintf(ue1_tx, sizeof(ue1_tx), "tcp://%s:2101", U1);
  snprintf(ue2_tx, sizeof(ue2_tx), "tcp://%s:2201", U2);
  void *ctx = zmq_ctx_new();
  pthread_t t1, t2;
  pthread_create(&t1, NULL, dl_thread, ctx);
  pthread_create(&t2, NULL, ul_thread, ctx);
  fprintf(stderr, "[c-broker] running\n");
  pthread_join(t1, NULL);
  return 0;
}
