import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { Observable, Observer } from '../../static/js/components/observable.js';

class Subject extends Observable {}
class Listener extends Observer {}

describe('Observable', () => {
    it('requires concrete subclasses', () => {
        assert.throws(() => new Observable(), /abstract class "Observable"/);
        assert.throws(() => new Observer(), /abstract class "Observer"/);
        assert.throws(() => new Subject().notifyObserversOfChangedProperty(), /abstract method/);
        assert.throws(() => new Listener().handleChangedProperty(), /abstract method/);
    });

    it('can remove one or all of the registered observers', () => {
        const subject = new Subject();
        const first = new Listener();
        const second = new Listener();
        subject.registerObserver(first);
        subject.registerObserver(second);
        assert.deepEqual(subject.observers, [first, second]);
        subject.removeObserver(first);
        subject.removeObserver(first);
        assert.equal(subject.observers.length, 1);
        assert.equal(subject.observers[0], second);
        subject.removeObservers();
        assert.deepEqual(subject.observers, []);
    });
});
