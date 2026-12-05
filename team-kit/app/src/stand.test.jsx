import { getProfile, getSession, login, logout } from './stand';

test('refresh is shared, keeps the session on a network failure and cannot invalidate a newer login', async () => {
  const response = (status, data) => Promise.resolve({
    status, ok: status < 400, json: async () => data,
  });
  const denied = () => response(401, { code: 10121 });
  const rejected = () => response(400, { code: 10110 });
  const tokens = (n) => ({ access_token: `access-${n}`, refresh_token: `refresh-${n}` });
  const originalFetch = global.fetch;
  global.fetch = jest.fn();
  try {
    fetch.mockResolvedValueOnce(await response(200, tokens(1)));
    await login('profile-one', 'demo');
    fetch.mockImplementationOnce(denied).mockRejectedValueOnce(new TypeError('offline'));
    await expect(getProfile()).rejects.toThrow('offline');
    expect(getSession().access_token).toBe('access-1');

    fetch.mockImplementationOnce(denied).mockImplementationOnce(denied)
      .mockImplementationOnce(() => response(200, tokens(2)))
      .mockImplementation(() => response(200, { profile: 'one' }));
    await expect(Promise.all([getProfile(), getProfile()])).resolves.toEqual([
      { profile: 'one' }, { profile: 'one' },
    ]);
    const refreshCalls = () => fetch.mock.calls.filter(([, options]) =>
      new URLSearchParams(options.body).get('grant_type') === 'refresh_token');
    expect(refreshCalls()).toHaveLength(2);
    expect(getSession().access_token).toBe('access-2');

    let release;
    let started;
    const refreshing = new Promise((resolve) => { started = resolve; });
    fetch.mockImplementationOnce(denied).mockImplementationOnce(() => {
      started();
      return new Promise((resolve) => { release = resolve; });
    });
    const stale = expect(getProfile()).rejects.toThrow('Сессия изменилась');
    await refreshing;
    fetch.mockImplementation(() => response(200, tokens(3)));
    await login('profile-one', 'demo');
    release(await rejected());
    await stale;
    expect(getSession().access_token).toBe('access-3');

    fetch.mockImplementationOnce(denied).mockImplementationOnce(rejected);
    await expect(getProfile()).rejects.toMatchObject({ status: 400, code: 10110 });
    expect(getSession()).toBeNull();
    expect(window.sessionStorage.getItem('motiv_stand_session')).toBeNull();
  } finally {
    logout();
    global.fetch = originalFetch;
  }
});
